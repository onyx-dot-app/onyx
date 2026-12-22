"""select_check_targets: a document is checked only when the user's own
user pair is its only grant (contracts 3.4, rules 1 and 2)."""

from collections.abc import Generator
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import pytest

from ee.onyx.db.personal_index_recheck import DocumentGrantRow
from ee.onyx.personal_index.check_target import CheckKind, CheckTarget
from ee.onyx.personal_index.recheck.selection import select_check_targets
from onyx.configs.constants import ANONYMOUS_USER_UUID
from onyx.connectors.personal_index.models import DocumentAccessCheck
from onyx.db.enums import AccessType, CCPairRole

_MODULE = "ee.onyx.personal_index.recheck.selection"
_ALICE = uuid4()
_BOB = uuid4()


def _user(user_id: UUID = _ALICE) -> MagicMock:
    user = MagicMock()
    user.id = user_id
    user.email = "alice@example.com"
    user.prior_emails = ["alice@old.example.com"]
    user.is_anonymous = str(user_id) == ANONYMOUS_USER_UUID
    return user


def _user_pair_row(
    document_id: str = "doc",
    *,
    owner: UUID = _ALICE,
    cc_pair_id: int = 10,
    connector_id: int = 1,
    hidden: bool = False,
) -> DocumentGrantRow:
    """A user pair row. A user pair is PERSONAL with the owner's credential,
    so it is in its owner's open set."""
    return DocumentGrantRow(
        document_id=document_id,
        cc_pair_id=cc_pair_id,
        connector_id=connector_id,
        credential_id=cc_pair_id + 100,
        integration_id=7,
        role=CCPairRole.USER,
        access_type=AccessType.PERSONAL,
        hidden_from_chat=hidden,
        credential_user_id=owner,
        search_time_check=False,
        is_granting=True,
        is_open=owner == _ALICE,
        is_acl=False,
        document_acl_match=False,
    )


def _standard_row(
    access_type: AccessType,
    *,
    is_open: bool = False,
    is_acl: bool = False,
    acl_match: bool = False,
    search_time_check: bool = False,
    role: CCPairRole = CCPairRole.STANDARD,
) -> DocumentGrantRow:
    return _user_pair_row(cc_pair_id=20, connector_id=2).model_copy(
        update={
            "role": role,
            "access_type": access_type,
            "credential_user_id": None,
            "is_open": is_open,
            "is_acl": is_acl,
            "document_acl_match": acl_match,
            "search_time_check": search_time_check,
        }
    )


@pytest.fixture
def rows() -> Generator[MagicMock, None, None]:
    with (
        patch(f"{_MODULE}.get_document_grant_rows") as get_rows,
        patch(f"{_MODULE}.get_user_external_group_ids", return_value=["ext-1"]),
    ):
        yield get_rows


def test_only_the_users_user_pair_is_checked(rows: MagicMock) -> None:
    rows.return_value = [_user_pair_row()]

    selection = select_check_targets(MagicMock(), _user(), ["doc"])

    assert selection.targets == {
        "doc": CheckTarget(
            kind=CheckKind.USER_PAIR,
            connector_id=1,
            integration_id=7,
            cc_pair_id=10,
            credential_id=110,
        )
    }
    assert selection.checks == {"doc": DocumentAccessCheck(document_id="doc")}
    kwargs = rows.call_args.kwargs
    assert kwargs["user_id"] == _ALICE
    assert kwargs["user_emails"] == ["alice@example.com", "alice@old.example.com"]
    assert kwargs["external_group_ids"] == ["ext-1"]


@pytest.mark.parametrize(
    "other",
    [
        pytest.param(_standard_row(AccessType.PUBLIC), id="public pair"),
        pytest.param(
            _standard_row(AccessType.PRIVATE, is_open=True), id="group or own pair"
        ),
        pytest.param(
            _standard_row(AccessType.PERSONAL, is_open=True), id="hand-made personal"
        ),
        pytest.param(
            _standard_row(AccessType.SYNC, is_acl=True, acl_match=True),
            id="synced to the user",
        ),
    ],
)
def test_another_grant_skips_the_check(
    rows: MagicMock, other: DocumentGrantRow
) -> None:
    rows.return_value = [_user_pair_row(), other]

    assert select_check_targets(MagicMock(), _user(), ["doc"]).targets == {}


@pytest.mark.parametrize(
    "other",
    [
        pytest.param(_standard_row(AccessType.PRIVATE), id="group pair of others"),
        pytest.param(
            _standard_row(AccessType.SYNC, is_acl=True), id="synced, ACL has no user"
        ),
        pytest.param(
            _standard_row(AccessType.SYNC, acl_match=True), id="synced, not ACL pair"
        ),
        pytest.param(
            _standard_row(
                AccessType.SYNC, is_acl=True, acl_match=True, search_time_check=True
            ),
            id="synced with search-time check",
        ),
        pytest.param(
            _standard_row(AccessType.PERSONAL, is_open=True, role=CCPairRole.CONTENT),
            id="content pair of the admin",
        ),
    ],
)
def test_a_grant_that_is_not_outright_keeps_the_check(
    rows: MagicMock, other: DocumentGrantRow
) -> None:
    rows.return_value = [_user_pair_row(), other]

    targets = select_check_targets(MagicMock(), _user(), ["doc"]).targets

    assert targets["doc"].kind == CheckKind.USER_PAIR


def test_another_users_user_pair_is_not_a_target(rows: MagicMock) -> None:
    # Rule 3: no grant for this user. The index filter decided; keep.
    rows.return_value = [_user_pair_row(owner=_BOB)]

    assert select_check_targets(MagicMock(), _user(), ["doc"]).targets == {}


def test_hidden_user_pair_is_hidden(rows: MagicMock) -> None:
    rows.return_value = [_user_pair_row(hidden=True)]

    target = select_check_targets(MagicMock(), _user(), ["doc"]).targets["doc"]

    assert target.kind == CheckKind.HIDDEN
    assert target.cc_pair_id == 10


def test_a_visible_user_pair_wins_over_a_hidden_one(rows: MagicMock) -> None:
    rows.return_value = [
        _user_pair_row(hidden=True),
        _user_pair_row(cc_pair_id=11, connector_id=3),
    ]

    target = select_check_targets(MagicMock(), _user(), ["doc"]).targets["doc"]

    assert target.kind == CheckKind.USER_PAIR
    assert target.cc_pair_id == 11


def test_anonymous_user_gets_no_target(rows: MagicMock) -> None:
    rows.return_value = [_user_pair_row(owner=UUID(ANONYMOUS_USER_UUID))]

    selection = select_check_targets(
        MagicMock(), _user(UUID(ANONYMOUS_USER_UUID)), ["doc"]
    )

    assert selection.targets == {}
    kwargs = rows.call_args.kwargs
    assert kwargs["user_id"] is None
    assert kwargs["user_emails"] == []
    assert kwargs["external_group_ids"] == []


def test_each_document_is_decided_alone(rows: MagicMock) -> None:
    rows.return_value = [
        _user_pair_row("checked"),
        _user_pair_row("public"),
        _standard_row(AccessType.PUBLIC).model_copy(update={"document_id": "public"}),
    ]

    targets = select_check_targets(
        MagicMock(), _user(), ["checked", "public", "absent"]
    ).targets

    assert set(targets) == {"checked"}


def test_own_non_granting_user_pair_drops_with_no_call(rows: MagicMock) -> None:
    # A DELETING pair (or one awaiting a permission sync) grants nothing,
    # but its chunks can still carry the user's access in the index.
    rows.return_value = [_user_pair_row().model_copy(update={"is_granting": False})]

    target = select_check_targets(MagicMock(), _user(), ["doc"]).targets["doc"]

    assert target.kind == CheckKind.HIDDEN
    assert target.cc_pair_id == 10


def test_non_granting_open_pair_is_not_an_outright_grant(rows: MagicMock) -> None:
    rows.return_value = [
        _user_pair_row().model_copy(update={"is_granting": False}),
        _standard_row(AccessType.PUBLIC).model_copy(update={"is_granting": False}),
    ]

    target = select_check_targets(MagicMock(), _user(), ["doc"]).targets["doc"]

    assert target.kind == CheckKind.HIDDEN


def test_a_granting_user_pair_wins_over_a_non_granting_one(rows: MagicMock) -> None:
    rows.return_value = [
        _user_pair_row().model_copy(update={"is_granting": False}),
        _user_pair_row(cc_pair_id=11, connector_id=3),
    ]

    target = select_check_targets(MagicMock(), _user(), ["doc"]).targets["doc"]

    assert target.kind == CheckKind.USER_PAIR
    assert target.cc_pair_id == 11


def test_a_document_with_no_pair_row_is_unlinked(rows: MagicMock) -> None:
    rows.return_value = [_user_pair_row("held")]

    selection = select_check_targets(MagicMock(), _user(), ["held", "orphan"])

    assert selection.unlinked == {"orphan"}
    assert set(selection.targets) == {"held"}


def test_a_document_with_only_non_granting_pairs_is_not_unlinked(
    rows: MagicMock,
) -> None:
    # Rule 3: its pairs grant this user nothing; the index filter decided.
    rows.return_value = [
        _standard_row(AccessType.PUBLIC).model_copy(update={"is_granting": False})
    ]

    selection = select_check_targets(MagicMock(), _user(), ["doc"])

    assert selection.unlinked == set()
    assert selection.targets == {}


def _checked_sync_row(
    *, acl_match: bool = True, cc_pair_id: int = 20, connector_id: int = 2
) -> DocumentGrantRow:
    return _standard_row(
        AccessType.SYNC, is_acl=True, acl_match=acl_match, search_time_check=True
    ).model_copy(update={"cc_pair_id": cc_pair_id, "connector_id": connector_id})


def _sync_target(kind: CheckKind, connector_id: int = 2) -> CheckTarget:
    return CheckTarget(
        kind=kind,
        connector_id=connector_id,
        integration_id=7,
        cc_pair_id=None,
        credential_id=None,
    )


def test_a_checked_synced_grant_is_a_sync_check(rows: MagicMock) -> None:
    rows.return_value = [_checked_sync_row()]

    selection = select_check_targets(MagicMock(), _user(), ["doc"])

    assert selection.targets == {"doc": _sync_target(CheckKind.SYNC_CHECK)}
    assert selection.checks["doc"].document_id == "doc"


def test_one_synced_pair_without_the_check_grants_outright(rows: MagicMock) -> None:
    rows.return_value = [
        _checked_sync_row(),
        _standard_row(AccessType.SYNC, is_acl=True, acl_match=True).model_copy(
            update={"cc_pair_id": 21, "connector_id": 3}
        ),
    ]

    assert select_check_targets(MagicMock(), _user(), ["doc"]).targets == {}


def test_a_hidden_user_pair_does_not_hide_a_sync_check(rows: MagicMock) -> None:
    rows.return_value = [_user_pair_row(hidden=True), _checked_sync_row()]

    target = select_check_targets(MagicMock(), _user(), ["doc"]).targets["doc"]

    assert target == _sync_target(CheckKind.SYNC_CHECK)


def test_a_visible_user_pair_comes_before_a_sync_check(rows: MagicMock) -> None:
    rows.return_value = [_user_pair_row(), _checked_sync_row()]

    target = select_check_targets(MagicMock(), _user(), ["doc"]).targets["doc"]

    assert target.kind == CheckKind.USER_PAIR


def test_anonymous_user_never_gets_a_sync_check(rows: MagicMock) -> None:
    rows.return_value = [_checked_sync_row()]

    target = select_check_targets(
        MagicMock(), _user(UUID(ANONYMOUS_USER_UUID)), ["doc"]
    ).targets["doc"]

    assert target == _sync_target(CheckKind.HIDDEN)


@pytest.mark.parametrize("anonymous", [False, True])
def test_a_checked_synced_document_whose_acl_dropped_the_user_is_ungranted(
    rows: MagicMock, anonymous: bool
) -> None:
    """A REVOKED re-check removed the user's email in Postgres; the chunks
    still carry it until the metadata sync writes the index. Postgres
    decides: it drops with no call."""
    rows.return_value = [_checked_sync_row(acl_match=False)]
    user = _user(UUID(ANONYMOUS_USER_UUID)) if anonymous else _user()

    selection = select_check_targets(MagicMock(), user, ["doc"])

    assert selection.targets == {}
    assert selection.ungranted == {"doc"}


@pytest.mark.parametrize(
    "other",
    [
        pytest.param(
            _standard_row(AccessType.SYNC, is_acl=True).model_copy(
                update={"cc_pair_id": 21, "connector_id": 3}
            ),
            id="unchecked synced pair",
        ),
    ],
)
def test_a_stale_acl_is_hidden_only_when_every_synced_pair_checks(
    rows: MagicMock, other: DocumentGrantRow
) -> None:
    rows.return_value = [_checked_sync_row(acl_match=False), other]

    assert select_check_targets(MagicMock(), _user(), ["doc"]).targets == {}


def test_a_non_granting_checked_pair_is_ungranted(rows: MagicMock) -> None:
    rows.return_value = [
        _checked_sync_row(acl_match=False).model_copy(update={"is_granting": False})
    ]

    selection = select_check_targets(MagicMock(), _user(), ["doc"])

    assert selection.targets == {}
    assert selection.ungranted == {"doc"}


# Stacks B and C together: the order of the conditional rules is USER_PAIR,
# CONTENT_WINDOW, SYNC_CHECK, HIDDEN, then ungranted (None below).


def _template_content_row() -> DocumentGrantRow:
    return _user_pair_row(cc_pair_id=5, connector_id=1).model_copy(
        update={"role": CCPairRole.CONTENT, "credential_user_id": _BOB}
    )


def _other_connector_sync_row(*, acl_match: bool = True) -> DocumentGrantRow:
    return _standard_row(
        AccessType.SYNC, is_acl=True, acl_match=acl_match, search_time_check=True
    ).model_copy(update={"connector_id": 3, "cc_pair_id": 30})


def _order_target(
    kind: CheckKind, connector_id: int, cc_pair_id: int | None = None
) -> CheckTarget:
    return CheckTarget(
        kind=kind,
        connector_id=connector_id,
        integration_id=7,
        cc_pair_id=cc_pair_id,
        credential_id=None if cc_pair_id is None else cc_pair_id + 100,
    )


@pytest.mark.parametrize(
    "doc_rows, window, anonymous, expected",
    [
        pytest.param(
            [_template_content_row(), _other_connector_sync_row()],
            {1: 5},
            False,
            _order_target(CheckKind.CONTENT_WINDOW, 1),
            id="window before sync check",
        ),
        pytest.param(
            [_template_content_row(), _other_connector_sync_row()],
            {},
            False,
            _order_target(CheckKind.SYNC_CHECK, 3),
            id="no window: sync check",
        ),
        pytest.param(
            [_template_content_row(), _other_connector_sync_row(acl_match=False)],
            {},
            False,
            None,
            id="no window, acl dropped the user: ungranted",
        ),
        pytest.param(
            [_template_content_row(), _other_connector_sync_row(acl_match=False)],
            {1: 5},
            False,
            _order_target(CheckKind.CONTENT_WINDOW, 1),
            id="window, acl dropped the user: the source decides",
        ),
        pytest.param(
            [_template_content_row(), _other_connector_sync_row(), _user_pair_row()],
            {1: 5},
            False,
            _order_target(CheckKind.USER_PAIR, 1, 10),
            id="own user pair first",
        ),
        pytest.param(
            [
                _template_content_row(),
                _other_connector_sync_row(),
                _user_pair_row(hidden=True),
            ],
            {1: 5},
            False,
            _order_target(CheckKind.CONTENT_WINDOW, 1),
            id="a hidden user pair does not hide the window",
        ),
        pytest.param(
            [_other_connector_sync_row(), _user_pair_row(hidden=True)],
            {},
            False,
            _order_target(CheckKind.SYNC_CHECK, 3),
            id="a hidden user pair does not hide a sync check",
        ),
        pytest.param(
            [_template_content_row(), _other_connector_sync_row()],
            {},
            True,
            _order_target(CheckKind.HIDDEN, 3),
            id="anonymous: hidden",
        ),
        pytest.param(
            [_template_content_row(), _other_connector_sync_row(acl_match=False)],
            {},
            True,
            None,
            id="anonymous, acl dropped: ungranted",
        ),
    ],
)
def test_the_order_of_the_conditional_rules(
    rows: MagicMock,
    doc_rows: list[DocumentGrantRow],
    window: dict[int, int],
    anonymous: bool,
    expected: CheckTarget | None,
) -> None:
    """A document that a content pair and a checked synced pair both hold is
    never kept unchecked: it is checked with the user's token, or it drops
    with no call."""
    rows.return_value = doc_rows
    user = _user(UUID(ANONYMOUS_USER_UUID)) if anonymous else _user()
    with patch(f"{_MODULE}.get_window_content_pair_ids", return_value=window):
        selection = select_check_targets(MagicMock(), user, ["doc"])

    if expected is None:
        assert selection.targets == {}
        assert selection.ungranted == {"doc"}
    else:
        assert selection.targets == {"doc": expected}
        assert selection.ungranted == set()
