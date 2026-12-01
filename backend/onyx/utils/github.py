import random
import re
from collections.abc import Mapping
from datetime import datetime, timezone
from time import sleep
from typing import Final
from urllib.parse import quote, unquote, urlparse

import requests
from pydantic import BaseModel, ConfigDict
from requests.structures import CaseInsensitiveDict

from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.utils.logger import setup_logger
from onyx.utils.retry_after import parse_retry_after_seconds
from onyx.utils.url import SSRFException, ssrf_safe_get

logger = setup_logger()

GITHUB_COMMIT_SHA_PATTERN: Final[re.Pattern[str]] = re.compile(r"^[0-9a-fA-F]{40}$")

_GITHUB_FETCH_TIMEOUT_SECONDS: Final[int] = 30
# Transient GitHub failures are retried with these bounds. A wait longer than
# the maximum (a rate limit that resets in minutes) fails at once instead.
GITHUB_MAX_RETRIES: Final = 3
GITHUB_RETRY_MAX_WAIT_SECONDS: Final = 30.0
_GITHUB_RETRY_BASE_SECONDS: Final = 1.0
# Server waits get this floor, so a past reset or a skewed clock still spaces
# out the retries; every wait also gets up to one base of jitter.
_GITHUB_RETRY_MIN_SECONDS: Final = 1.0
_GITHUB_SERVER_ERROR_STATUSES: Final = frozenset({500, 502, 503, 504})
# An anonymous answer with one of these statuses is retried with the login.
_GITHUB_LOGIN_FALLBACK_STATUSES: Final = (
    frozenset({401, 403, 404, 429}) | _GITHUB_SERVER_ERROR_STATUSES
)
GITHUB_REPOSITORY_NOT_FOUND: Final = (
    "Repository or branch not found. Check the URL. If the repository is "
    "private, connect GitHub and try again."
)
# Tests point these at a fake GitHub.
GITHUB_API_BASE_URL = "https://api.github.com"
GITHUB_ARCHIVE_BASE_URL = "https://codeload.github.com"
GITHUB_REPOSITORY_COMPONENT_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"[A-Za-z0-9_.-]+"
)


def github_rate_limit_status(status: int, headers: Mapping[str, str]) -> bool:
    """Whether a GitHub answer is a rate limit, primary or secondary."""
    return status == 429 or (
        status == 403
        and (headers.get("X-RateLimit-Remaining") == "0" or "Retry-After" in headers)
    )


def github_retry_wait(
    retry: int, headers: Mapping[str, str], *, rate_limited: bool
) -> float | None:
    """Seconds to wait before retry number ``retry`` (from 0): the server's
    Retry-After, else the reset when no quota remains, else exponential
    backoff. None for a rate limit that gives neither: GitHub asks for at
    least a minute before retrying it, so it is not retried. Jitter keeps
    parallel callers from retrying together."""
    wait = parse_retry_after_seconds(headers.get("Retry-After"))
    reset = headers.get("X-RateLimit-Reset")
    if (
        wait is None
        and headers.get("X-RateLimit-Remaining") == "0"
        and reset is not None
        and reset.isdigit()
    ):
        wait = int(reset) - datetime.now(timezone.utc).timestamp()
    if wait is None and rate_limited:
        return None
    base = (
        _GITHUB_RETRY_BASE_SECONDS * 2**retry
        if wait is None
        else max(wait, _GITHUB_RETRY_MIN_SECONDS)
    )
    return base + _GITHUB_RETRY_BASE_SECONDS * random.random()


def github_rate_limited(headers: Mapping[str, str]) -> OnyxError:
    """GitHub's limit error, with the reset time from its headers when given."""
    reset = headers.get("X-RateLimit-Reset")
    reset_at = (
        datetime.fromtimestamp(int(reset), tz=timezone.utc)
        if reset is not None and reset.isdigit()
        else None
    )
    when = (
        f"It resets at {reset_at:%H:%M} UTC."
        if reset_at is not None
        else "Try again in a few minutes."
    )
    return OnyxError(
        OnyxErrorCode.RATE_LIMITED,
        f"GitHub's API rate limit has been reached. {when} "
        "Connect GitHub to raise the limit.",
        extra={"reset_at": reset_at.isoformat()} if reset_at is not None else None,
    )


class GitHubSource(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True)

    owner: str
    repo: str
    tree_tail: tuple[str, ...] = ()


class GitHubRevision(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True)

    revision: str
    subpath: str | None


def parse_github_source(source: str) -> GitHubSource:
    """Parse a GitHub repository or repository-folder source."""
    value = source.strip().rstrip("/")
    if not value:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "Enter a GitHub repository URL or owner/repository.",
        )

    tree_tail: tuple[str, ...] = ()
    if value.lower().startswith(("github.com/", "www.github.com/")):
        value = f"https://{value}"
    if "://" not in value:
        source_parts = value.removesuffix(".git").split("/")
        if len(source_parts) != 2:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                "Enter a GitHub repository URL or owner/repository.",
            )
        owner, repo = source_parts
    else:
        parsed = urlparse(value)
        if parsed.scheme != "https" or parsed.hostname not in {
            "github.com",
            "www.github.com",
        }:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                "Enter an HTTPS github.com repository URL.",
            )
        source_parts = tuple(unquote(part) for part in parsed.path.split("/") if part)
        if len(source_parts) < 2:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                "Invalid GitHub repository URL.",
            )
        owner, repo = source_parts[0], source_parts[1].removesuffix(".git")
        if len(source_parts) > 2:
            if len(source_parts) >= 4 and source_parts[2] == "tree":
                tree_tail = source_parts[3:]
            else:
                raise OnyxError(
                    OnyxErrorCode.INVALID_INPUT,
                    "Enter a repository URL or a URL for a folder within a repository.",
                )

    if not all(
        GITHUB_REPOSITORY_COMPONENT_PATTERN.fullmatch(part) for part in (owner, repo)
    ):
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "Invalid GitHub repository URL.",
        )
    return GitHubSource(owner=owner, repo=repo, tree_tail=tree_tail)


def _github_get(
    url: str,
    *,
    authorization: str | None = None,
    stream: bool = False,
    follow_redirects: bool = True,
    login_fallback: bool = False,
    max_retries: int = GITHUB_MAX_RETRIES,
) -> requests.Response:
    """GET with up to ``max_retries`` retries for rate limits, server errors
    and lost connections. Returns the last response when it is not retried,
    for the caller to map. With ``login_fallback`` (an anonymous attempt that
    a logged-in request follows), an answer is returned at once so the
    fallback is not delayed; a lost connection is still retried."""
    headers = (
        {
            "Accept": "application/vnd.github+json",
            "Authorization": authorization,
        }
        if authorization is not None
        else None
    )
    retry = 0
    while True:
        last_try = retry >= max_retries
        try:
            response = ssrf_safe_get(
                url,
                headers=headers,
                timeout=_GITHUB_FETCH_TIMEOUT_SECONDS,
                stream=stream,
                follow_redirects=follow_redirects,
            )
        except SSRFException as exc:
            raise OnyxError(
                OnyxErrorCode.BAD_GATEWAY,
                "Couldn't securely connect to GitHub. Try again.",
            ) from exc
        except requests.RequestException as exc:
            transient = isinstance(
                exc, (requests.ConnectionError, requests.Timeout)
            ) and not isinstance(exc, requests.exceptions.SSLError)
            if transient and not last_try:
                wait = github_retry_wait(
                    retry, CaseInsensitiveDict(), rate_limited=False
                )
                if wait is None:
                    raise RuntimeError("Bug: only a rate limit has no retry wait")
                logger.info(
                    "GitHub request failed (%s); retrying in %.1fs",
                    type(exc).__name__,
                    wait,
                )
                sleep(wait)
                retry += 1
                continue
            if isinstance(exc, requests.Timeout):
                raise OnyxError(
                    OnyxErrorCode.GATEWAY_TIMEOUT,
                    "GitHub took too long to respond. Try again.",
                ) from exc
            raise OnyxError(
                OnyxErrorCode.BAD_GATEWAY,
                "Could not reach GitHub. Check your connection and try again.",
            ) from exc
        status = response.status_code
        rate_limited = github_rate_limit_status(status, response.headers)
        if (
            last_try
            or login_fallback
            or not (status in _GITHUB_SERVER_ERROR_STATUSES or rate_limited)
        ):
            return response
        wait = github_retry_wait(retry, response.headers, rate_limited=rate_limited)
        if wait is None or wait > GITHUB_RETRY_MAX_WAIT_SECONDS:
            return response
        response.close()
        logger.info("GitHub answered %s; retrying in %.1fs", status, wait)
        sleep(wait)
        retry += 1


def _github_failure(
    status: int, headers: Mapping[str, str], used_authorization: bool
) -> OnyxError:
    """The error for a GitHub repository request that did not succeed."""
    if status == 401:
        return OnyxError(
            OnyxErrorCode.UNAUTHENTICATED,
            "Your GitHub connection has expired. Reconnect GitHub, then try again.",
        )
    if github_rate_limit_status(status, headers):
        return github_rate_limited(headers)
    if status == 403 and used_authorization:
        return OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "GitHub denied access to this repository. Confirm that your connected account has access and has authorized organization SSO if required.",
        )
    if status in {403, 404}:
        return OnyxError(OnyxErrorCode.NOT_FOUND, GITHUB_REPOSITORY_NOT_FOUND)
    return OnyxError(
        OnyxErrorCode.BAD_GATEWAY,
        "Couldn't load the repository from GitHub. Try again in a few minutes.",
    )


def github_default_branch(
    source: GitHubSource, authorization_header: str | None = None
) -> str:
    """The repository's default branch. Raises when GitHub does not give it."""
    repository_url = (
        f"{GITHUB_API_BASE_URL}/repos/{quote(source.owner, safe='')}/"
        f"{quote(source.repo, safe='')}"
    )
    response = _github_get(repository_url, login_fallback=bool(authorization_header))
    used_authorization = False
    if response.status_code in _GITHUB_LOGIN_FALLBACK_STATUSES and authorization_header:
        response.close()
        response = _github_get(repository_url, authorization=authorization_header)
        used_authorization = True
    with response:
        if response.status_code != 200:
            raise _github_failure(
                response.status_code, response.headers, used_authorization
            )
        try:
            branch = response.json().get("default_branch")
        except (requests.JSONDecodeError, ValueError, AttributeError):
            branch = None
    if not isinstance(branch, str) or not branch:
        raise OnyxError(
            OnyxErrorCode.BAD_GATEWAY,
            "GitHub returned an unreadable repository. Try again.",
        )
    return branch


def resolve_github_revision(
    source: GitHubSource,
    authorization_header: str | None = None,
    *,
    revision: str | None = None,
    subpath: str | None = None,
) -> GitHubRevision:
    """Resolve a repository source to an immutable commit and optional subpath."""
    normalized_subpath = subpath.rstrip("/") if subpath else None
    if normalized_subpath and (
        "\\" in normalized_subpath
        or any(part in {"", ".", ".."} for part in normalized_subpath.split("/"))
    ):
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "Invalid repository folder.",
        )
    if revision is not None:
        if not GITHUB_COMMIT_SHA_PATTERN.fullmatch(revision):
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                "Invalid repository revision.",
            )
        return GitHubRevision(
            revision=revision.lower(),
            subpath=normalized_subpath,
        )

    encoded_owner = quote(source.owner, safe="")
    encoded_repo = quote(source.repo, safe="")
    ref_parts = source.tree_tail or ("HEAD",)
    candidates = [
        ("/".join(ref_parts[:index]), "/".join(ref_parts[index:]) or None)
        for index in range(len(ref_parts), 0, -1)
    ]
    last_status = 404
    last_headers: Mapping[str, str] = CaseInsensitiveDict()
    used_authorization = False
    for candidate_ref, candidate_subpath in candidates:
        commit_url = (
            f"{GITHUB_API_BASE_URL}/repos/{encoded_owner}/{encoded_repo}/"
            f"commits/{quote(candidate_ref, safe='')}"
        )
        response = _github_get(commit_url, login_fallback=bool(authorization_header))
        if (
            response.status_code in _GITHUB_LOGIN_FALLBACK_STATUSES
            and authorization_header
        ):
            response.close()
            response = _github_get(
                commit_url,
                authorization=authorization_header,
            )
            used_authorization = True
        with response:
            # GitHub answers 422 for a branch, tag or commit that does not exist.
            last_status = 404 if response.status_code == 422 else response.status_code
            last_headers = response.headers
            if response.status_code != 200:
                continue
            try:
                response_body = response.json()
                sha = response_body.get("sha")
            except (requests.JSONDecodeError, ValueError, AttributeError) as exc:
                raise OnyxError(
                    OnyxErrorCode.BAD_GATEWAY,
                    "GitHub returned an unreadable repository revision. Try again.",
                ) from exc
            if not isinstance(sha, str) or not GITHUB_COMMIT_SHA_PATTERN.fullmatch(sha):
                raise OnyxError(
                    OnyxErrorCode.BAD_GATEWAY,
                    "GitHub returned an invalid repository revision. Try again.",
                )
            return GitHubRevision(
                revision=sha.lower(),
                subpath=candidate_subpath,
            )

    if last_status == 404 and source.tree_tail:
        repository_url = f"{GITHUB_API_BASE_URL}/repos/{encoded_owner}/{encoded_repo}"
        with _github_get(
            repository_url,
            authorization=authorization_header if used_authorization else None,
        ) as response:
            repository_found = response.status_code == 200
        if repository_found:
            raise OnyxError(
                OnyxErrorCode.NOT_FOUND,
                f"The branch or folder '{'/'.join(source.tree_tail)}' is not in "
                f"{source.owner}/{source.repo}.",
            )
    raise _github_failure(last_status, last_headers, used_authorization)


def download_github_archive(
    source: GitHubSource,
    revision: str,
    authorization_header: str | None = None,
    *,
    max_size_bytes: int,
) -> bytes:
    """Download a bounded tarball without forwarding credentials to archive hosts."""
    # An interrupted read starts the download again. Only the first attempt's
    # requests retry on their own, so the retries do not multiply.
    for attempt in range(GITHUB_MAX_RETRIES + 1):
        max_retries = GITHUB_MAX_RETRIES if attempt == 0 else 0
        encoded_owner = quote(source.owner, safe="")
        encoded_repo = quote(source.repo, safe="")
        encoded_revision = quote(revision, safe="")
        archive_url = (
            f"{GITHUB_ARCHIVE_BASE_URL}/{encoded_owner}/{encoded_repo}/tar.gz/"
            f"{encoded_revision}"
        )
        response = _github_get(
            archive_url,
            stream=True,
            login_fallback=authorization_header is not None,
            max_retries=max_retries,
        )
        if response.status_code != 200 and authorization_header is not None:
            response.close()
            redirect_response = _github_get(
                f"{GITHUB_API_BASE_URL}/repos/{encoded_owner}/{encoded_repo}"
                f"/tarball/{encoded_revision}",
                authorization=authorization_header,
                follow_redirects=False,
                max_retries=max_retries,
            )
            with redirect_response:
                if redirect_response.status_code == 401:
                    raise OnyxError(
                        OnyxErrorCode.UNAUTHENTICATED,
                        "Your GitHub connection has expired. Reconnect GitHub, then try again.",
                    )
                if github_rate_limit_status(
                    redirect_response.status_code, redirect_response.headers
                ):
                    raise github_rate_limited(redirect_response.headers)
                if redirect_response.status_code == 403:
                    raise OnyxError(
                        OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
                        "GitHub denied access to this repository. Confirm that your connected account has access and has authorized organization SSO if required.",
                    )
                if redirect_response.status_code == 404:
                    raise OnyxError(
                        OnyxErrorCode.NOT_FOUND,
                        "Repository or revision not found. Check the URL and your GitHub access.",
                    )
                if redirect_response.status_code not in {301, 302, 307, 308}:
                    raise OnyxError(
                        OnyxErrorCode.BAD_GATEWAY,
                        "Couldn't download the repository from GitHub. Try again in a few minutes.",
                    )
                archive_url = redirect_response.headers.get("Location", "")
                if not archive_url:
                    raise OnyxError(
                        OnyxErrorCode.BAD_GATEWAY,
                        "GitHub didn't provide a repository download. Try again.",
                    )
            response = _github_get(archive_url, stream=True, max_retries=max_retries)

        with response:
            if github_rate_limit_status(response.status_code, response.headers):
                raise github_rate_limited(response.headers)
            if response.status_code in {403, 404}:
                raise OnyxError(
                    OnyxErrorCode.NOT_FOUND,
                    "Repository or revision not found. Check the URL. If the repository is private, connect GitHub and try again.",
                )
            if response.status_code != 200:
                raise OnyxError(
                    OnyxErrorCode.BAD_GATEWAY,
                    "Couldn't download the repository from GitHub. Try again in a few minutes.",
                )
            archive_chunks: list[bytes] = []
            archive_size = 0
            try:
                for chunk in response.iter_content(chunk_size=64 * 1024):
                    if not chunk:
                        continue
                    archive_size += len(chunk)
                    if archive_size > max_size_bytes:
                        raise OnyxError(
                            OnyxErrorCode.PAYLOAD_TOO_LARGE,
                            f"Repository download exceeds the {max_size_bytes // (1024 * 1024)} MiB limit. Remove large files or use a smaller repository.",
                        )
                    archive_chunks.append(chunk)
            except requests.RequestException as exc:
                # A TLS failure does not heal on a new request.
                if attempt == GITHUB_MAX_RETRIES or isinstance(
                    exc, requests.exceptions.SSLError
                ):
                    raise OnyxError(
                        OnyxErrorCode.BAD_GATEWAY,
                        "The GitHub repository download was interrupted. Try again.",
                    ) from exc
                wait = github_retry_wait(
                    attempt, CaseInsensitiveDict(), rate_limited=False
                )
                if wait is None:
                    raise RuntimeError("Bug: only a rate limit has no retry wait")
                logger.info(
                    "GitHub archive download interrupted; retrying in %.1fs", wait
                )
                sleep(wait)
                continue
            return b"".join(archive_chunks)

    raise RuntimeError("Bug: the download loop always returns or raises")
