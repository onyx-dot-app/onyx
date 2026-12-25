"""Check notices: counts per (connector, reason), the merge across queries,
and the model text, which names no document."""

import pytest

from ee.onyx.personal_index.check_target import CheckKind, CheckTarget
from ee.onyx.personal_index.recheck.notices import (
    DroppedDocument,
    NoticeConnector,
    build_recheck_notices,
)
from onyx.configs.constants import DocumentSource
from onyx.context.search.models import RecheckNotice, RecheckNoticeReason
from onyx.tools.tool_implementations.search.recheck_notices import (
    merge_recheck_notices,
    recheck_notice_text,
    recheck_notices_note,
)


def _target(connector_id: int) -> CheckTarget:
    return CheckTarget(
        kind=CheckKind.USER_PAIR,
        connector_id=connector_id,
        integration_id=7,
        cc_pair_id=connector_id * 10,
        credential_id=None,
    )


def _dropped(
    connector_id: int, reason: RecheckNoticeReason, document_id: str
) -> DroppedDocument:
    return DroppedDocument(
        target=_target(connector_id), reason=reason, document_id=document_id
    )


def _notice(
    reason: RecheckNoticeReason, count: int, connector_id: int = 1
) -> RecheckNotice:
    return RecheckNotice(
        source=DocumentSource.GOOGLE_DRIVE,
        connector_id=connector_id,
        connector_name="Google Drive",
        integration_id=7,
        reason=reason,
        document_count=count,
    )


def test_build_counts_distinct_documents_per_connector_and_reason() -> None:
    unknown = RecheckNoticeReason.UNKNOWN
    revoked = RecheckNoticeReason.REVOKED
    dropped = [
        _dropped(1, unknown, "a"),
        _dropped(1, unknown, "a"),
        _dropped(1, unknown, "b"),
        _dropped(1, revoked, "c"),
        _dropped(2, unknown, "d"),
    ]
    connectors = {
        1: NoticeConnector(name="Google Drive", source=DocumentSource.GOOGLE_DRIVE),
        2: NoticeConnector(name="Google Drive", source=DocumentSource.GOOGLE_DRIVE),
    }

    assert build_recheck_notices(dropped, connectors) == [
        _notice(unknown, 2),
        _notice(revoked, 1),
        _notice(unknown, 1, connector_id=2),
    ]


def test_merge_keeps_the_largest_count_per_connector_and_reason() -> None:
    merged = merge_recheck_notices(
        [
            _notice(RecheckNoticeReason.UNKNOWN, 2),
            _notice(RecheckNoticeReason.UNKNOWN, 3),
            _notice(RecheckNoticeReason.REVOKED, 1),
            _notice(RecheckNoticeReason.UNKNOWN, 1),
        ]
    )

    assert merged == [
        _notice(RecheckNoticeReason.UNKNOWN, 3),
        _notice(RecheckNoticeReason.REVOKED, 1),
    ]


@pytest.mark.parametrize(
    "reason,expected",
    [
        (RecheckNoticeReason.UNKNOWN, "could not confirm"),
        (RecheckNoticeReason.CREDENTIAL_ERROR, "must reconnect Google Drive"),
        (RecheckNoticeReason.REVOKED, "no longer has access"),
        (RecheckNoticeReason.NOT_CONNECTED, "has not connected Google Drive"),
    ],
)
def test_text_per_reason(reason: RecheckNoticeReason, expected: str) -> None:
    assert expected in recheck_notice_text(_notice(reason, 3))


def test_note_joins_notices_and_is_empty_without_any() -> None:
    assert recheck_notices_note([]) == ""
    note = recheck_notices_note(
        [
            _notice(RecheckNoticeReason.UNKNOWN, 1),
            _notice(RecheckNoticeReason.REVOKED, 5),
        ]
    )
    assert note.startswith("1 result from the user's Google Drive index")
    assert "5 results were left out" in note
