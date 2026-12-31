import random
import re
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from time import sleep
from typing import Final
from urllib.parse import quote, unquote, urlparse

import requests
from pydantic import BaseModel, ConfigDict, JsonValue

from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.utils.logger import setup_logger
from onyx.utils.retry_after import parse_retry_after_seconds
from onyx.utils.url import SSRFException, ssrf_safe_get, ssrf_safe_request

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
_GITHUB_LOGIN_FALLBACK_STATUSES: Final = (
    frozenset({401, 403, 404, 429}) | _GITHUB_SERVER_ERROR_STATUSES
)
GITHUB_REPOSITORY_NOT_FOUND: Final = (
    "Repository or branch not found. Check the URL. If the repository is "
    "private, connect GitHub and try again."
)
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
    backoff. None when the server asks for more than
    ``GITHUB_RETRY_MAX_WAIT_SECONDS``, or for a rate limit that gives neither:
    GitHub asks for at least a minute before retrying it, so it is not
    retried. Jitter keeps parallel callers from retrying together and never
    takes the wait past the maximum."""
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
    if wait is not None and wait > GITHUB_RETRY_MAX_WAIT_SECONDS:
        return None
    base = (
        _GITHUB_RETRY_BASE_SECONDS * 2**retry
        if wait is None
        else max(wait, _GITHUB_RETRY_MIN_SECONDS)
    )
    return min(
        base + _GITHUB_RETRY_BASE_SECONDS * random.random(),
        GITHUB_RETRY_MAX_WAIT_SECONDS,
    )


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


class _GitHubTransientError(Exception):
    """A GitHub failure that a new attempt of the operation can avoid.
    ``error`` is the user-facing error when no attempt is left."""

    def __init__(
        self, error: OnyxError, headers: Mapping[str, str] | None = None
    ) -> None:
        super().__init__(error.detail)
        self.error = error
        self.headers: Mapping[str, str] = headers if headers is not None else {}


def _with_github_retries[T](attempt: Callable[[], T]) -> T:
    """Run a whole GitHub operation, and run it again after a transient
    failure, up to ``GITHUB_MAX_RETRIES`` more times. A rate limit without a
    usable wait, or one that asks for a wait over
    ``GITHUB_RETRY_MAX_WAIT_SECONDS``, fails at once."""
    retry = 0
    while True:
        try:
            return attempt()
        except _GitHubTransientError as exc:
            wait = (
                github_retry_wait(
                    retry,
                    exc.headers,
                    rate_limited=exc.error.error_code == OnyxErrorCode.RATE_LIMITED,
                )
                if retry < GITHUB_MAX_RETRIES
                else None
            )
            if wait is None:
                raise exc.error from exc
            logger.info("%s Retrying in %.1fs", exc.error.detail, wait)
            sleep(wait)
            retry += 1


def _github_get(
    url: str,
    *,
    authorization: str | None = None,
    stream: bool = False,
    follow_redirects: bool = True,
) -> requests.Response:
    """One GET. Returns any answer for the caller to map; a lost connection
    or a body cut off mid-read raises a transient error."""
    headers = (
        {
            "Accept": "application/vnd.github+json",
            "Authorization": authorization,
        }
        if authorization is not None
        else None
    )
    try:
        return ssrf_safe_get(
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
        error = (
            OnyxError(
                OnyxErrorCode.GATEWAY_TIMEOUT,
                "GitHub took too long to respond. Try again.",
            )
            if isinstance(exc, requests.Timeout)
            else OnyxError(
                OnyxErrorCode.BAD_GATEWAY,
                "Could not reach GitHub. Check your connection and try again.",
            )
        )
        if isinstance(
            exc,
            (
                requests.ConnectionError,
                requests.Timeout,
                requests.exceptions.ChunkedEncodingError,
            ),
        ) and not isinstance(exc, requests.exceptions.SSLError):
            raise _GitHubTransientError(error) from exc
        raise error from exc


def _github_failure(
    status: int, headers: Mapping[str, str], used_authorization: bool
) -> OnyxError | _GitHubTransientError:
    """The error for a GitHub repository request that did not succeed. Rate
    limits and server errors are transient."""
    if status == 401:
        return OnyxError(
            OnyxErrorCode.UNAUTHENTICATED,
            "Your GitHub connection has expired. Reconnect GitHub, then try again.",
        )
    if github_rate_limit_status(status, headers):
        return _GitHubTransientError(github_rate_limited(headers), headers)
    if status == 403 and used_authorization:
        return OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "GitHub denied access to this repository. Confirm that your connected account has access and has authorized organization SSO if required.",
        )
    if status in {403, 404}:
        return OnyxError(OnyxErrorCode.NOT_FOUND, GITHUB_REPOSITORY_NOT_FOUND)
    error = OnyxError(
        OnyxErrorCode.BAD_GATEWAY,
        "Couldn't load the repository from GitHub. Try again in a few minutes.",
    )
    if status in _GITHUB_SERVER_ERROR_STATUSES:
        return _GitHubTransientError(error, headers)
    return error


def _github_api_get(
    url: str, authorization_header: str | None, *, login_first: bool = False
) -> requests.Response | None:
    """A successful API answer, anonymous first and then with the login when
    one exists and the anonymous answer failed. ``login_first`` asks with the
    login before that. None when GitHub has no such resource (404, or 422 for
    a ref that names no commit)."""
    if login_first and authorization_header:
        response = _github_get(url, authorization=authorization_header)
        if response.status_code == 200:
            return response
        response.close()
    response = _github_get(url)
    used_authorization = False
    if response.status_code in _GITHUB_LOGIN_FALLBACK_STATUSES and authorization_header:
        response.close()
        response = _github_get(url, authorization=authorization_header)
        used_authorization = True
    if response.status_code == 200:
        return response
    response.close()
    if response.status_code in {404, 422}:
        return None
    raise _github_failure(response.status_code, response.headers, used_authorization)


def github_default_branch(
    source: GitHubSource, authorization_header: str | None = None
) -> str:
    """The repository's default branch. Raises when GitHub does not give it."""
    repository_url = (
        f"{GITHUB_API_BASE_URL}/repos/{quote(source.owner, safe='')}/"
        f"{quote(source.repo, safe='')}"
    )

    def attempt() -> str:
        response = _github_api_get(repository_url, authorization_header)
        if response is None:
            raise OnyxError(OnyxErrorCode.NOT_FOUND, GITHUB_REPOSITORY_NOT_FOUND)
        with response:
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

    return _with_github_retries(attempt)


def resolve_github_revision(
    source: GitHubSource,
    authorization_header: str | None = None,
    *,
    revision: str | None = None,
    subpath: str | None = None,
    login_first: bool = False,
) -> GitHubRevision:
    """Resolve a repository source to an immutable commit and optional subpath.
    GitHub caches an anonymous answer for up to a minute, so ``login_first``
    is for a caller that needs a commit pushed just now."""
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

    repository_url = (
        f"{GITHUB_API_BASE_URL}/repos/{quote(source.owner, safe='')}/"
        f"{quote(source.repo, safe='')}"
    )
    ref_parts = source.tree_tail or ("HEAD",)
    candidates = [
        ("/".join(ref_parts[:index]), "/".join(ref_parts[index:]) or None)
        for index in range(len(ref_parts), 0, -1)
    ]

    def attempt() -> GitHubRevision:
        for candidate_ref, candidate_subpath in candidates:
            response = _github_api_get(
                f"{repository_url}/commits/{quote(candidate_ref, safe='')}",
                authorization_header,
                login_first=login_first,
            )
            if response is None:
                continue
            with response:
                try:
                    sha = response.json().get("sha")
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
            return GitHubRevision(revision=sha.lower(), subpath=candidate_subpath)

        if source.tree_tail:
            repository = _github_api_get(repository_url, authorization_header)
            if repository is not None:
                repository.close()
                raise OnyxError(
                    OnyxErrorCode.NOT_FOUND,
                    f"The branch or folder '{'/'.join(source.tree_tail)}' is not in "
                    f"{source.owner}/{source.repo}.",
                )
        raise OnyxError(OnyxErrorCode.NOT_FOUND, GITHUB_REPOSITORY_NOT_FOUND)

    return _with_github_retries(attempt)


def download_github_archive(
    source: GitHubSource,
    revision: str,
    authorization_header: str | None = None,
    *,
    max_size_bytes: int,
) -> bytes:
    """Download a bounded tarball without forwarding credentials to archive
    hosts. A failed or interrupted download starts again from the first
    request."""
    encoded_owner = quote(source.owner, safe="")
    encoded_repo = quote(source.repo, safe="")
    encoded_revision = quote(revision, safe="")

    def attempt() -> bytes:
        response = _github_get(
            f"{GITHUB_ARCHIVE_BASE_URL}/{encoded_owner}/{encoded_repo}/tar.gz/"
            f"{encoded_revision}",
            stream=True,
        )
        if response.status_code != 200 and authorization_header is not None:
            response.close()
            archive_url = (
                f"{GITHUB_API_BASE_URL}/repos/{encoded_owner}/{encoded_repo}"
                f"/tarball/{encoded_revision}"
            )
            # A renamed repository first redirects to its new API URL, which
            # needs the login too.
            for _ in range(2):
                with _github_get(
                    archive_url,
                    authorization=authorization_header,
                    follow_redirects=False,
                ) as redirect_response:
                    if redirect_response.status_code not in {301, 302, 307, 308}:
                        raise _github_failure(
                            redirect_response.status_code,
                            redirect_response.headers,
                            used_authorization=True,
                        )
                    archive_url = redirect_response.headers.get("Location", "")
                if not archive_url.startswith(f"{GITHUB_API_BASE_URL}/"):
                    break
            if not archive_url:
                raise OnyxError(
                    OnyxErrorCode.BAD_GATEWAY,
                    "GitHub didn't provide a repository download. Try again.",
                )
            response = _github_get(archive_url, stream=True)

        with response:
            if response.status_code != 200:
                raise _github_failure(
                    response.status_code, response.headers, used_authorization=False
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
                interrupted = OnyxError(
                    OnyxErrorCode.BAD_GATEWAY,
                    "The GitHub repository download was interrupted. Try again.",
                )
                if isinstance(exc, requests.exceptions.SSLError):
                    raise interrupted from exc
                raise _GitHubTransientError(interrupted) from exc
            return b"".join(archive_chunks)

    return _with_github_retries(attempt)


def _hook_request(
    method: str,
    source: GitHubSource,
    authorization_header: str,
    path: str = "",
    body: JsonValue = None,
) -> requests.Response | None:
    """One repository hooks API call, or None when GitHub cannot be reached."""
    repository = f"{quote(source.owner, safe='')}/{quote(source.repo, safe='')}"

    def send(url: str) -> requests.Response:
        return ssrf_safe_request(
            url,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": authorization_header,
            },
            timeout=_GITHUB_FETCH_TIMEOUT_SECONDS,
            method=method,
            json=body,
        )

    try:
        response = send(f"{GITHUB_API_BASE_URL}/repos/{repository}/hooks{path}")
        # A renamed repository redirects to its API URL by id.
        renamed_url = response.headers.get("Location", "")
        if response.status_code == 307 and renamed_url.startswith(
            f"{GITHUB_API_BASE_URL}/"
        ):
            response = send(renamed_url)
        return response
    except (SSRFException, requests.RequestException) as exc:
        logger.warning("GitHub hook %s on %s failed: %s", method, repository, exc)
        return None


def save_github_push_hook(
    source: GitHubSource,
    authorization_header: str,
    *,
    url: str,
    secret: str,
    hook_id: int | None,
) -> int | None:
    """The id of the webhook that sends each push to ``url``: ``hook_id``
    updated, or a new one when GitHub has no such hook. None when GitHub
    refuses, for example to a login that is not a repository admin."""
    config = {"url": url, "content_type": "json", "secret": secret}
    if hook_id is not None:
        response = _hook_request(
            "PATCH",
            source,
            authorization_header,
            f"/{hook_id}",
            {"active": True, "config": config},
        )
        if response is None or response.status_code != 404:
            updated = response is not None and response.status_code == 200
            return hook_id if updated else None
    body: JsonValue = {"name": "web", "events": ["push"], "config": config}
    response = _hook_request("POST", source, authorization_header, body=body)
    if response is None or response.status_code != 201:
        logger.info("GitHub refused a push webhook on %s/%s", source.owner, source.repo)
        return None
    try:
        new_id = response.json()["id"]
    except (ValueError, KeyError, TypeError):
        return None
    return new_id if isinstance(new_id, int) else None


def ping_github_hook(
    source: GitHubSource, authorization_header: str, hook_id: int
) -> None:
    _hook_request("POST", source, authorization_header, f"/{hook_id}/pings")


class GitHubHookCleanup(BaseModel):
    """A hook to delete after a commit. The authorizations are read before the
    delete, which can remove a login's GitHub connection."""

    source: GitHubSource
    hook_id: int
    authorizations: list[str]

    def delete(self) -> None:
        """Best effort: a hook left behind gets 404 answers from Onyx. GitHub
        refuses a login that is not a repository admin, so each one is tried."""
        for authorization in self.authorizations:
            response = _hook_request(
                "DELETE", self.source, authorization, f"/{self.hook_id}"
            )
            if response is not None and response.status_code == 204:
                return
