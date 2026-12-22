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
