"""Unit tests for onyx.utils.github."""

import time
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime, timezone, tzinfo
from unittest.mock import MagicMock, patch

import pytest
import requests
from requests.structures import CaseInsensitiveDict

from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.utils import github
from onyx.utils.github import (
    GITHUB_MAX_RETRIES,
    GITHUB_RETRY_MAX_WAIT_SECONDS,
    GitHubSource,
    download_github_archive,
    github_default_branch,
    github_retry_wait,
    parse_github_source,
    resolve_github_revision,
)

_SOURCE = GitHubSource(owner="onyx-dot-app", repo="onyx")


@pytest.fixture(autouse=True)
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Records retry waits instead of sleeping."""
    recorded: list[float] = []
    monkeypatch.setattr(github, "sleep", recorded.append)
    return recorded


class TestParseGithubSource:
    def test_preserves_unsplit_tree_tail_for_revision_resolution(self) -> None:
        source = parse_github_source(
            "https://github.com/onyx-dot-app/onyx/tree/feature/foo/backend/onyx",
        )

        assert source.owner == "onyx-dot-app"
        assert source.repo == "onyx"
        assert source.tree_tail == ("feature", "foo", "backend", "onyx")

    @pytest.mark.parametrize(
        "source",
        [
            "http://github.com/onyx-dot-app/onyx",
            "git@github.com:onyx-dot-app/onyx",
            "https://gitlab.com/onyx-dot-app/onyx",
            "https://github.com/onyx-dot-app/onyx/issues",
        ],
    )
    def test_rejects_sources_outside_the_import_contract(self, source: str) -> None:
        with pytest.raises(OnyxError) as exc_info:
            parse_github_source(source)

        assert exc_info.value.error_code == OnyxErrorCode.INVALID_INPUT


def _mock_response(
    chunks: Iterable[bytes],
    status_code: int = 200,
    headers: Mapping[str, str] | None = None,
) -> MagicMock:
    """Build a MagicMock that quacks like a streamed ``requests.Response``."""
    response = MagicMock(spec=requests.Response)
    response.status_code = status_code
    response.headers = headers or {}
    response.iter_content.return_value = iter(list(chunks))
    if status_code >= 400:
        response.raise_for_status.side_effect = requests.HTTPError(
            f"HTTP {status_code}"
        )
    else:
        response.raise_for_status.return_value = None
    response.__enter__.return_value = response
    response.__exit__.return_value = False
    return response


class TestDownloadGithubArchive:
    def test_returns_concatenated_body(self) -> None:
        response = _mock_response([b"foo", b"bar", b"baz"])
        with patch(
            "onyx.utils.github.ssrf_safe_get", return_value=response
        ) as mock_get:
            result = download_github_archive(
                _SOURCE,
                "HEAD",
                max_size_bytes=500 * 1024 * 1024,
            )

        assert result == b"foobarbaz"
        mock_get.assert_called_once()

    def test_skips_empty_keepalive_chunks(self) -> None:
        response = _mock_response([b"foo", b"", b"bar"])
        with patch("onyx.utils.github.ssrf_safe_get", return_value=response):
            assert (
                download_github_archive(
                    _SOURCE,
                    "HEAD",
                    max_size_bytes=500 * 1024 * 1024,
                )
                == b"foobar"
            )

    def test_builds_tarball_url_from_owner_and_name(self) -> None:
        response = _mock_response([b""])
        with patch(
            "onyx.utils.github.ssrf_safe_get", return_value=response
        ) as mock_get:
            download_github_archive(
                parse_github_source("https://github.com/onyx-dot-app/onyx.git"),
                "HEAD",
                max_size_bytes=500 * 1024 * 1024,
            )

        called_url = mock_get.call_args.args[0]
        assert called_url == "https://codeload.github.com/onyx-dot-app/onyx/tar.gz/HEAD"

    def test_uses_token_only_for_private_repo_fallback(self) -> None:
        public_response = _mock_response([], status_code=404)
        redirect_response = _mock_response(
            [],
            status_code=302,
            headers={"Location": "https://codeload.github.com/signed/archive"},
        )
        # A renamed repository redirects to its API URL by id first.
        renamed_response = _mock_response(
            [],
            status_code=301,
            headers={"Location": "https://api.github.com/repositories/1/tarball/HEAD"},
        )
        archive_response = _mock_response([b"archive"])
        with patch(
            "onyx.utils.github.ssrf_safe_get",
            side_effect=[
                public_response,
                renamed_response,
                redirect_response,
                archive_response,
            ],
        ) as mock_get:
            download_github_archive(
                _SOURCE,
                "HEAD",
                "Bearer ghp_secret",
                max_size_bytes=500 * 1024 * 1024,
            )

        public_request, *authenticated_requests, archive_request = (
            call.kwargs for call in mock_get.call_args_list
        )
        assert public_request["headers"] is None
        for request in authenticated_requests:
            assert request["headers"]["Authorization"] == "Bearer ghp_secret"
            assert request["follow_redirects"] is False
        assert archive_request["headers"] is None

    def test_omits_authorization_header_when_no_token(self) -> None:
        response = _mock_response([b""])
        with patch(
            "onyx.utils.github.ssrf_safe_get", return_value=response
        ) as mock_get:
            download_github_archive(
                _SOURCE,
                "HEAD",
                max_size_bytes=500 * 1024 * 1024,
            )

        assert mock_get.call_args.kwargs["headers"] is None

    def test_streams_archive_with_timeout(self) -> None:
        response = _mock_response([b""])
        with patch(
            "onyx.utils.github.ssrf_safe_get", return_value=response
        ) as mock_get:
            download_github_archive(
                _SOURCE,
                "HEAD",
                max_size_bytes=500 * 1024 * 1024,
            )

        kwargs = mock_get.call_args.kwargs
        assert kwargs["stream"] is True
        assert kwargs["follow_redirects"] is True
        assert kwargs["timeout"] == 30

    def test_raises_when_exceeds_max_size(self) -> None:
        response = _mock_response([b"x" * 10, b"x" * 10])
        with patch("onyx.utils.github.ssrf_safe_get", return_value=response):
            with pytest.raises(OnyxError) as exc_info:
                download_github_archive(
                    _SOURCE,
                    "HEAD",
                    max_size_bytes=15,
                )

        assert exc_info.value.error_code == OnyxErrorCode.PAYLOAD_TOO_LARGE

    def test_propagates_http_errors(self) -> None:
        response = _mock_response([], status_code=404)
        with patch("onyx.utils.github.ssrf_safe_get", return_value=response):
            with pytest.raises(OnyxError) as exc_info:
                download_github_archive(
                    _SOURCE,
                    "HEAD",
                    max_size_bytes=500 * 1024 * 1024,
                )

        assert exc_info.value.error_code == OnyxErrorCode.NOT_FOUND

    @pytest.mark.parametrize(
        ("status", "headers", "error_code", "detail"),
        [
            (
                401,
                {},
                OnyxErrorCode.UNAUTHENTICATED,
                "Your GitHub connection has expired. Reconnect GitHub, then try again.",
            ),
            (
                403,
                {"X-RateLimit-Remaining": "0"},
                OnyxErrorCode.RATE_LIMITED,
                "GitHub's API rate limit has been reached. Try again in a few "
                "minutes. Connect GitHub to raise the limit.",
            ),
            (
                403,
                {},
                OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
                "GitHub denied access to this repository. Confirm that your "
                "connected account has access and has authorized organization "
                "SSO if required.",
            ),
            (404, {}, OnyxErrorCode.NOT_FOUND, github.GITHUB_REPOSITORY_NOT_FOUND),
            (
                200,
                {},
                OnyxErrorCode.BAD_GATEWAY,
                "Couldn't load the repository from GitHub. Try again in a few minutes.",
            ),
        ],
    )
    def test_logged_in_archive_failure_matches_the_repository_errors(
        self,
        status: int,
        headers: dict[str, str],
        error_code: OnyxErrorCode,
        detail: str,
    ) -> None:
        public_response = _mock_response([], status_code=404)
        redirect_response = _mock_response(
            [], status_code=status, headers=CaseInsensitiveDict(headers)
        )
        with patch(
            "onyx.utils.github.ssrf_safe_get",
            side_effect=[public_response, redirect_response],
        ):
            with pytest.raises(OnyxError) as exc_info:
                download_github_archive(
                    _SOURCE,
                    _SHA,
                    "Bearer token",
                    max_size_bytes=500 * 1024 * 1024,
                )

        assert exc_info.value.error_code == error_code
        assert exc_info.value.detail == detail


class TestRateLimitHeaders:
    @pytest.mark.parametrize("lookup", [github_default_branch, resolve_github_revision])
    def test_lowercase_rate_limit_headers_give_the_rate_limit_error(
        self, lookup: Callable[[GitHubSource, str | None], object]
    ) -> None:
        def limited(*_args: object, **_kwargs: object) -> MagicMock:
            return _mock_response(
                [],
                status_code=403,
                headers=CaseInsensitiveDict(
                    {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1800000000"}
                ),
            )

        with patch("onyx.utils.github.ssrf_safe_get", side_effect=limited):
            with pytest.raises(OnyxError) as exc_info:
                lookup(_SOURCE, "Bearer ghp_secret")

        assert exc_info.value.error_code == OnyxErrorCode.RATE_LIMITED
        assert exc_info.value.extra == {"reset_at": "2027-01-15T08:00:00+00:00"}


_SHA = "a" * 40


def _commit_response() -> MagicMock:
    response = _mock_response([])
    response.json.return_value = {"sha": _SHA}
    return response


def _interrupted() -> MagicMock:
    response = _mock_response([], status_code=200)
    response.iter_content.side_effect = requests.exceptions.ChunkedEncodingError()
    return response


def _redirect() -> MagicMock:
    return _mock_response(
        [],
        status_code=302,
        headers=CaseInsensitiveDict({"Location": "https://codeload.github.com/x"}),
    )


def _rate_limited(reset_in_seconds: int) -> MagicMock:
    return _mock_response(
        [],
        status_code=403,
        headers=CaseInsensitiveDict(
            {
                "X-RateLimit-Remaining": "0",
                "X-RateLimit-Reset": str(int(time.time()) + reset_in_seconds),
            }
        ),
    )


def _download(authorization: str | None = None) -> bytes:
    return download_github_archive(_SOURCE, _SHA, authorization, max_size_bytes=1024)


class TestRetries:
    """Each operation runs at most ``GITHUB_MAX_RETRIES + 1`` times; a run is
    every request it makes plus the archive read."""

    @pytest.mark.parametrize(
        ("authorization", "requests_per_attempt"), [(None, 1), ("Bearer token", 2)]
    )
    def test_server_errors_stop_after_the_last_attempt(
        self,
        authorization: str | None,
        requests_per_attempt: int,
        waits: list[float],
    ) -> None:
        with (
            patch(
                "onyx.utils.github.ssrf_safe_get",
                side_effect=lambda *_a, **_k: _mock_response([], status_code=503),
            ) as get,
            pytest.raises(OnyxError) as exc_info,
        ):
            _download(authorization)

        assert exc_info.value.error_code == OnyxErrorCode.BAD_GATEWAY
        assert get.call_count == (GITHUB_MAX_RETRIES + 1) * requests_per_attempt
        assert len(waits) == GITHUB_MAX_RETRIES

    def test_revision_server_errors_stop_after_the_last_attempt(
        self, waits: list[float]
    ) -> None:
        with (
            patch(
                "onyx.utils.github.ssrf_safe_get",
                side_effect=lambda *_a, **_k: _mock_response([], status_code=503),
            ) as get,
            pytest.raises(OnyxError) as exc_info,
        ):
            resolve_github_revision(_SOURCE)

        assert exc_info.value.error_code == OnyxErrorCode.BAD_GATEWAY
        assert get.call_count == GITHUB_MAX_RETRIES + 1
        assert len(waits) == GITHUB_MAX_RETRIES

    def test_server_error_then_success(self, waits: list[float]) -> None:
        with patch(
            "onyx.utils.github.ssrf_safe_get",
            side_effect=[_mock_response([], status_code=503), _commit_response()],
        ) as get:
            assert resolve_github_revision(_SOURCE).revision == _SHA

        assert get.call_count == 2
        assert len(waits) == 1

    def test_retry_after_is_waited_for(self, waits: list[float]) -> None:
        limited = _mock_response(
            [], status_code=429, headers=CaseInsensitiveDict({"Retry-After": "5"})
        )
        with patch(
            "onyx.utils.github.ssrf_safe_get",
            side_effect=[limited, _mock_response([b"archive"])],
        ) as get:
            assert _download() == b"archive"

        assert get.call_count == 2
        assert len(waits) == 1
        assert 5.0 <= waits[0] < 6.0

    def test_retry_after_at_the_cap_is_waited_for(
        self, waits: list[float], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(github.random, "random", lambda: 0.99)
        limited = _mock_response(
            [],
            status_code=429,
            headers=CaseInsensitiveDict(
                {"Retry-After": str(int(GITHUB_RETRY_MAX_WAIT_SECONDS))}
            ),
        )
        with patch(
            "onyx.utils.github.ssrf_safe_get",
            side_effect=[limited, _commit_response()],
        ) as get:
            assert resolve_github_revision(_SOURCE).revision == _SHA

        assert get.call_count == 2
        assert waits == [GITHUB_RETRY_MAX_WAIT_SECONDS]

    def test_retry_after_just_over_the_cap_fails_at_once(
        self, waits: list[float]
    ) -> None:
        limited = _mock_response(
            [],
            status_code=429,
            headers=CaseInsensitiveDict(
                {"Retry-After": str(int(GITHUB_RETRY_MAX_WAIT_SECONDS) + 1)}
            ),
        )
        with (
            patch("onyx.utils.github.ssrf_safe_get", return_value=limited) as get,
            pytest.raises(OnyxError) as exc_info,
        ):
            resolve_github_revision(_SOURCE)

        assert exc_info.value.error_code == OnyxErrorCode.RATE_LIMITED
        assert get.call_count == 1
        assert waits == []

    def test_long_retry_after_fails_at_once(self, waits: list[float]) -> None:
        limited = _mock_response(
            [],
            status_code=429,
            headers=CaseInsensitiveDict(
                {"Retry-After": str(int(GITHUB_RETRY_MAX_WAIT_SECONDS) + 60)}
            ),
        )
        with (
            patch("onyx.utils.github.ssrf_safe_get", return_value=limited) as get,
            pytest.raises(OnyxError) as exc_info,
        ):
            resolve_github_revision(_SOURCE)

        assert exc_info.value.error_code == OnyxErrorCode.RATE_LIMITED
        assert get.call_count == 1
        assert waits == []

    def test_near_rate_limit_reset_is_waited_for(self, waits: list[float]) -> None:
        with patch(
            "onyx.utils.github.ssrf_safe_get",
            side_effect=[_rate_limited(10), _commit_response()],
        ) as get:
            assert resolve_github_revision(_SOURCE).revision == _SHA

        assert get.call_count == 2
        assert len(waits) == 1
        assert 0 < waits[0] <= 11

    @pytest.mark.parametrize("operation", ["revision", "download"])
    def test_far_rate_limit_reset_gives_the_rate_limit_error(
        self, operation: str, waits: list[float]
    ) -> None:
        with (
            patch(
                "onyx.utils.github.ssrf_safe_get", return_value=_rate_limited(3600)
            ) as get,
            pytest.raises(OnyxError) as exc_info,
        ):
            if operation == "revision":
                resolve_github_revision(_SOURCE)
            else:
                _download()

        assert exc_info.value.error_code == OnyxErrorCode.RATE_LIMITED
        assert "It resets at" in exc_info.value.detail
        assert get.call_count == 1
        assert waits == []

    def test_rate_limit_without_a_wait_header_fails_at_once(
        self, waits: list[float]
    ) -> None:
        """GitHub asks for a minute before retrying a secondary rate limit,
        which is past the wait cap, so the rate-limit error comes at once."""
        with (
            patch(
                "onyx.utils.github.ssrf_safe_get",
                return_value=_mock_response([], status_code=429),
            ) as get,
            pytest.raises(OnyxError) as exc_info,
        ):
            _download()

        assert exc_info.value.error_code == OnyxErrorCode.RATE_LIMITED
        assert get.call_count == 1
        assert waits == []

    def test_interrupted_read_starts_the_download_again(
        self, waits: list[float]
    ) -> None:
        with patch(
            "onyx.utils.github.ssrf_safe_get",
            side_effect=[_interrupted(), _mock_response([b"archive"])],
        ) as get:
            assert _download() == b"archive"

        assert get.call_count == 2
        assert len(waits) == 1

    def test_interrupted_reads_stop_after_the_last_attempt(
        self, waits: list[float]
    ) -> None:
        with (
            patch(
                "onyx.utils.github.ssrf_safe_get",
                side_effect=lambda *_a, **_k: _interrupted(),
            ) as get,
            pytest.raises(OnyxError) as exc_info,
        ):
            _download()

        assert exc_info.value.error_code == OnyxErrorCode.BAD_GATEWAY
        assert "interrupted" in exc_info.value.detail
        assert get.call_count == GITHUB_MAX_RETRIES + 1
        assert len(waits) == GITHUB_MAX_RETRIES

    def test_interrupted_logged_in_read_runs_the_whole_download_again(
        self, waits: list[float]
    ) -> None:
        refused = _mock_response([], status_code=404)
        responses = [refused, _redirect(), _interrupted()] + [
            _mock_response([], status_code=404),
            _redirect(),
            _mock_response([b"archive"]),
        ]
        with patch("onyx.utils.github.ssrf_safe_get", side_effect=responses) as get:
            assert _download("Bearer token") == b"archive"

        assert get.call_count == 6
        assert len(waits) == 1

    def test_interrupted_reads_and_server_errors_share_the_attempts(
        self, waits: list[float]
    ) -> None:
        responses = [_interrupted()] + [
            _mock_response([], status_code=503) for _ in range(GITHUB_MAX_RETRIES)
        ]
        with (
            patch("onyx.utils.github.ssrf_safe_get", side_effect=responses) as get,
            pytest.raises(OnyxError) as exc_info,
        ):
            _download()

        assert exc_info.value.error_code == OnyxErrorCode.BAD_GATEWAY
        assert get.call_count == GITHUB_MAX_RETRIES + 1
        assert len(waits) == GITHUB_MAX_RETRIES

    @pytest.mark.parametrize(
        "error",
        [
            requests.ConnectionError(),
            requests.Timeout(),
            requests.exceptions.ChunkedEncodingError(),
        ],
    )
    def test_lost_connection_is_retried(
        self, error: requests.RequestException, waits: list[float]
    ) -> None:
        with patch(
            "onyx.utils.github.ssrf_safe_get",
            side_effect=[error, _commit_response()],
        ) as get:
            assert resolve_github_revision(_SOURCE).revision == _SHA

        assert get.call_count == 2
        assert len(waits) == 1

    def test_tls_error_is_not_retried(self, waits: list[float]) -> None:
        with (
            patch(
                "onyx.utils.github.ssrf_safe_get",
                side_effect=requests.exceptions.SSLError(),
            ) as get,
            pytest.raises(OnyxError) as exc_info,
        ):
            resolve_github_revision(_SOURCE)

        assert exc_info.value.error_code == OnyxErrorCode.BAD_GATEWAY
        assert get.call_count == 1
        assert waits == []

    def test_tls_failure_during_the_read_is_not_retried(
        self, waits: list[float]
    ) -> None:
        broken = _mock_response([], status_code=200)
        broken.iter_content.side_effect = requests.exceptions.SSLError()
        with (
            patch("onyx.utils.github.ssrf_safe_get", return_value=broken) as get,
            pytest.raises(OnyxError) as exc_info,
        ):
            _download()

        assert exc_info.value.error_code == OnyxErrorCode.BAD_GATEWAY
        assert get.call_count == 1
        assert waits == []

    @pytest.mark.parametrize(
        ("status", "authorization", "request_count"),
        [(404, None, 1), (404, "Bearer token", 2), (422, "Bearer token", 1)],
    )
    def test_missing_revision_is_not_retried(
        self,
        authorization: str | None,
        request_count: int,
        status: int,
        waits: list[float],
    ) -> None:
        with (
            patch(
                "onyx.utils.github.ssrf_safe_get",
                side_effect=lambda *_a, **_k: _mock_response([], status_code=status),
            ) as get,
            pytest.raises(OnyxError) as exc_info,
        ):
            resolve_github_revision(_SOURCE, authorization)

        assert exc_info.value.error_code == OnyxErrorCode.NOT_FOUND
        assert get.call_count == request_count
        assert waits == []

    def test_expired_login_is_not_retried(self, waits: list[float]) -> None:
        with (
            patch(
                "onyx.utils.github.ssrf_safe_get",
                return_value=_mock_response([], status_code=401),
            ) as get,
            pytest.raises(OnyxError) as exc_info,
        ):
            resolve_github_revision(_SOURCE, "Bearer token")

        assert exc_info.value.error_code == OnyxErrorCode.UNAUTHENTICATED
        assert get.call_count == 2
        assert waits == []

    @pytest.mark.parametrize("status", [429, 503])
    def test_anonymous_failure_goes_straight_to_the_login(
        self, status: int, waits: list[float]
    ) -> None:
        failed = _mock_response(
            [], status_code=status, headers=CaseInsensitiveDict({"Retry-After": "1"})
        )
        with patch(
            "onyx.utils.github.ssrf_safe_get",
            side_effect=[failed, _commit_response()],
        ) as get:
            assert resolve_github_revision(_SOURCE, "Bearer token").revision == _SHA

        assert waits == []
        assert get.call_count == 2
        assert get.call_args_list[0].kwargs["headers"] is None
        assert get.call_args_list[1].kwargs["headers"]["Authorization"] == (
            "Bearer token"
        )


class TestRetryWait:
    def test_retry_after_comes_first_with_jitter(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(github.random, "random", lambda: 0.5)
        headers = CaseInsensitiveDict(
            {
                "Retry-After": "5",
                "X-RateLimit-Remaining": "0",
                "X-RateLimit-Reset": str(int(time.time()) + 20),
            }
        )
        assert github_retry_wait(0, headers, rate_limited=True) == 5.5

    def test_past_reset_waits_at_least_the_floor(self) -> None:
        headers = CaseInsensitiveDict(
            {
                "X-RateLimit-Remaining": "0",
                "X-RateLimit-Reset": str(int(time.time()) - 60),
            }
        )
        wait = github_retry_wait(0, headers, rate_limited=True)
        assert wait is not None
        assert 1.0 <= wait < 2.0

    def test_reset_is_waited_for_when_no_quota_remains(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)

        class FrozenDatetime(datetime):
            @classmethod
            def now(cls, tz: tzinfo | None = None) -> "FrozenDatetime":  # noqa: ARG003
                return cls.fromtimestamp(now.timestamp(), tz=timezone.utc)

        monkeypatch.setattr(github, "datetime", FrozenDatetime)
        monkeypatch.setattr(github.random, "random", lambda: 0.0)
        headers = CaseInsensitiveDict(
            {
                "X-RateLimit-Remaining": "0",
                "X-RateLimit-Reset": str(int(now.timestamp()) + 10),
            }
        )
        assert github_retry_wait(0, headers, rate_limited=True) == 10.0

    def test_rate_limit_with_quota_left_and_no_retry_after_is_not_retried(
        self,
    ) -> None:
        headers = CaseInsensitiveDict(
            {
                "X-RateLimit-Remaining": "12",
                "X-RateLimit-Reset": str(int(time.time()) + 10),
            }
        )
        assert github_retry_wait(0, headers, rate_limited=True) is None

    def test_rate_limit_without_a_wait_header_is_not_retried(self) -> None:
        empty: CaseInsensitiveDict[str] = CaseInsensitiveDict()
        assert github_retry_wait(0, empty, rate_limited=True) is None

    def test_backoff_grows_with_jitter(self) -> None:
        empty: CaseInsensitiveDict[str] = CaseInsensitiveDict()
        first = github_retry_wait(0, empty, rate_limited=False)
        third = github_retry_wait(2, empty, rate_limited=False)
        assert first is not None and third is not None
        assert 1.0 <= first < 2.0
        assert 4.0 <= third < 5.0
