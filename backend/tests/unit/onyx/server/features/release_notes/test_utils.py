"""Unit tests for release notes fetch gating."""

from unittest.mock import Mock, patch

import httpx
import pytest

from onyx.server.features.release_notes import utils


def test_airgapped_skips_github_fetch() -> None:
    """ONYX_AIRGAPPED short-circuits before any fetch machinery runs."""
    with (
        patch.object(utils, "ONYX_AIRGAPPED", True),
        patch.object(utils, "is_cache_stale") as stale,
        patch.object(
            utils.httpx,
            "get",
            side_effect=AssertionError("must not fetch when air-gapped"),
        ),
    ):
        utils.ensure_release_notes_fresh_and_notify(db_session=Mock())
        stale.assert_not_called()


@pytest.mark.parametrize("previous_etag", [None, '"previous"'])
def test_database_failure_does_not_mark_changelog_as_processed(
    previous_etag: str | None,
) -> None:
    """A failed notification write must not make the next refresh return 304."""
    current_etag = '"current"'
    metadata: dict[str, bytes] = {}
    if previous_etag is not None:
        metadata[utils.REDIS_KEY_ETAG] = previous_etag.encode()

    def store_metadata(key: str, value: str, ex: int) -> None:
        assert ex == utils.REDIS_CACHE_TTL
        metadata[key] = value.encode()

    cache = Mock()
    cache.get.side_effect = metadata.get
    cache.set.side_effect = store_metadata
    lock = cache.lock.return_value
    lock.acquire.return_value = True
    lock.owned.return_value = True

    def fetch_changelog(
        url: str, *, headers: dict[str, str], timeout: float, follow_redirects: bool
    ) -> httpx.Response:
        assert timeout == utils.FETCH_TIMEOUT
        assert follow_redirects
        request = httpx.Request("GET", url, headers=headers)
        if headers.get("If-None-Match") == current_etag:
            return httpx.Response(304, request=request)
        return httpx.Response(
            200,
            headers={"ETag": current_etag},
            text='<Update label="v5.2.0" description="December 24">New</Update>',
            request=request,
        )

    db_session = Mock()
    with (
        patch.object(utils, "ONYX_AIRGAPPED", False),
        patch.object(utils, "INSTANCE_TYPE", "self_hosted"),
        patch.object(utils, "__version__", "v5.1.0"),
        patch.object(utils, "is_cache_stale", return_value=True),
        patch.object(utils, "get_shared_cache_backend", return_value=cache),
        patch.object(utils.httpx, "get", side_effect=fetch_changelog) as fetch,
        patch.object(
            utils,
            "create_release_notifications_for_versions",
            side_effect=[RuntimeError("temporary write failure"), 1],
        ) as create,
    ):
        utils.ensure_release_notes_fresh_and_notify(db_session)
        assert metadata[utils.REDIS_KEY_FETCHED_AT]

        # Each call represents the next scheduled refresh; the source has not
        # changed since the failed write.
        utils.ensure_release_notes_fresh_and_notify(db_session)
        utils.ensure_release_notes_fresh_and_notify(db_session)

    previous_headers = (
        {"If-None-Match": previous_etag} if previous_etag is not None else {}
    )
    assert [call.kwargs["headers"] for call in fetch.call_args_list] == [
        previous_headers,
        previous_headers,
        {"If-None-Match": current_etag},
    ]
    assert create.call_count == 2
    assert create.call_args_list[0] == create.call_args_list[1]
    assert create.call_args.args[0] is db_session
    assert [entry.version for entry in create.call_args.args[1]] == ["v5.2.0"]
    assert metadata[utils.REDIS_KEY_ETAG] == current_etag.encode()
    assert lock.release.call_count == 3
