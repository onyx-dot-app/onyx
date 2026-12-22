"""select_check_targets for content-pair documents (stack B, F13): checked
for a user in the window before their first listing (CONTENT_WINDOW), and
dropped with no call when nothing else grants them."""

from collections.abc import Generator
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import pytest

from ee.onyx.db.personal_index_recheck import DocumentGrantRow
from ee.onyx.personal_index.check_target import CheckKind, CheckTarget
from ee.onyx.personal_index.recheck.selection import select_check_targets
from onyx.configs.constants import ANONYMOUS_USER_UUID
from onyx.db.enums import AccessType, CCPairRole

_MODULE = "ee.onyx.personal_index.recheck.selection"
_ALICE = uuid4()
_ADMIN = uuid4()
_CONNECTOR = 1
_WINDOW = CheckTarget(
    kind=CheckKind.CONTENT_WINDOW,
    connector_id=_CONNECTOR,
    integration_id=7,
    cc_pair_id=None,
    credential_id=None,
)


def _user(user_id: UUID = _ALICE) -> MagicMock:
    user = MagicMock()
    user.id = user_id
    user.email = "alice@example.com"
    user.prior_emails = []
    user.is_anonymous = str(user_id) == ANONYMOUS_USER_UUID
    return user


def _row(
    role: CCPairRole,
    *,
    cc_pair_id: int,
    owner: UUID | None,
    connector_id: int = _CONNECTOR,
    access_type: AccessType = AccessType.PERSONAL,
    is_granting: bool = True,
    is_open: bool = False,
) -> DocumentGrantRow:
    return DocumentGrantRow(
        document_id="doc",
        cc_pair_id=cc_pair_id,
        connector_id=connector_id,
        credential_id=cc_pair_id + 100,
        integration_id=7,
        role=role,
        access_type=access_type,
        hidden_from_chat=False,
        credential_user_id=owner,
        search_time_check=False,
        is_granting=is_granting,
        is_open=is_open,
        is_acl=False,
        document_acl_match=False,
    )


def _content_row(*, is_granting: bool = True) -> DocumentGrantRow:
    return _row(CCPairRole.CONTENT, cc_pair_id=5, owner=_ADMIN, is_granting=is_granting)


@pytest.fixture
def window() -> Generator[tuple[MagicMock, MagicMock], None, None]:
    """(get_document_grant_rows, get_window_content_pair_ids) mocks."""
    with (
        patch(f"{_MODULE}.get_document_grant_rows") as get_rows,
        patch(f"{_MODULE}.get_user_external_group_ids", return_value=[]),
        patch(f"{_MODULE}.get_window_content_pair_ids") as get_window,
    ):
        yield get_rows, get_window


def test_content_document_in_the_window_is_checked_with_the_users_token(
    window: tuple[MagicMock, MagicMock],
) -> None:
    get_rows, get_window = window
    get_rows.return_value = [_content_row()]
    get_window.return_value = {_CONNECTOR: 5}

    selection = select_check_targets(MagicMock(), _user(), ["doc"])

    assert selection.targets == {"doc": _WINDOW}
    assert set(selection.checks) == {"doc"}
    assert get_window.call_args.args[1:] == (_ALICE,)


@pytest.mark.parametrize(
    "rows",
    [
        pytest.param([_content_row()], id="content pair only"),
        pytest.param(
            [_content_row(), _row(CCPairRole.USER, cc_pair_id=11, owner=uuid4())],
            id="another user's pair",
        ),
        pytest.param([_content_row(is_granting=False)], id="deleting content pair"),
    ],
)
def test_content_document_outside_the_window_drops_with_no_call(
    window: tuple[MagicMock, MagicMock], rows: list[DocumentGrantRow]
) -> None:
    get_rows, get_window = window
    get_rows.return_value = rows
    get_window.return_value = {}

    selection = select_check_targets(MagicMock(), _user(), ["doc"])
    assert selection.targets == {}
    assert selection.ungranted == {"doc"}


def test_a_non_granting_content_pair_is_no_window(
    window: tuple[MagicMock, MagicMock],
) -> None:
    get_rows, get_window = window
    get_rows.return_value = [_content_row(is_granting=False)]
    get_window.return_value = {_CONNECTOR: 5}

    selection = select_check_targets(MagicMock(), _user(), ["doc"])
    assert selection.targets == {}
    assert selection.ungranted == {"doc"}


def test_the_users_own_user_pair_wins_over_the_window(
    window: tuple[MagicMock, MagicMock],
) -> None:
    get_rows, get_window = window
    get_rows.return_value = [
        _content_row(),
        _row(CCPairRole.USER, cc_pair_id=10, owner=_ALICE, is_open=True),
    ]
    get_window.return_value = {_CONNECTOR: 5}

    target = select_check_targets(MagicMock(), _user(), ["doc"]).targets["doc"]

    assert target.kind == CheckKind.USER_PAIR
    assert target.cc_pair_id == 10


def test_an_outright_grant_keeps_a_content_document(
    window: tuple[MagicMock, MagicMock],
) -> None:
    get_rows, get_window = window
    get_rows.return_value = [
        _content_row(),
        _row(
            CCPairRole.STANDARD,
            cc_pair_id=20,
            owner=None,
            connector_id=2,
            access_type=AccessType.PUBLIC,
        ),
    ]
    get_window.return_value = {}

    assert select_check_targets(MagicMock(), _user(), ["doc"]).targets == {}


def test_the_anonymous_user_never_gets_the_window(
    window: tuple[MagicMock, MagicMock],
) -> None:
    get_rows, get_window = window
    get_rows.return_value = [_content_row()]

    selection = select_check_targets(
        MagicMock(), _user(UUID(ANONYMOUS_USER_UUID)), ["doc"]
    )

    assert selection.targets == {}
    assert selection.ungranted == {"doc"}
    get_window.assert_not_called()


@pytest.mark.parametrize(
    "row",
    [
        pytest.param(
            _row(
                CCPairRole.STANDARD,
                cc_pair_id=20,
                owner=None,
                connector_id=2,
                access_type=AccessType.PRIVATE,
            ),
            id="a private pair the user cannot open",
        ),
        pytest.param(
            _row(
                CCPairRole.STANDARD,
                cc_pair_id=20,
                owner=None,
                connector_id=2,
                access_type=AccessType.PUBLIC,
                is_granting=False,
            ),
            id="a public pair that grants nothing now",
        ),
    ],
)
def test_an_ungranted_document_drops_in_and_out_of_a_window(
    window: tuple[MagicMock, MagicMock], row: DocumentGrantRow
) -> None:
    """The window clause of the index query matches by cc_pair_id, so a
    stale index can return a document that Postgres grants the user through
    no pair. It drops with or without a window: Postgres decides."""
    get_rows, get_window = window
    get_rows.return_value = [row]

    get_window.return_value = {_CONNECTOR: 5}
    selection = select_check_targets(MagicMock(), _user(), ["doc"])
    assert selection.targets == {}
    assert selection.ungranted == {"doc"}

    # The window ended between the index query and the selection.
    get_window.return_value = {}
    selection = select_check_targets(MagicMock(), _user(), ["doc"])
    assert selection.targets == {}
    assert selection.ungranted == {"doc"}


def test_no_window_query_when_every_document_is_granted_outright(
    window: tuple[MagicMock, MagicMock],
) -> None:
    get_rows, get_window = window
    get_rows.return_value = [
        _row(
            CCPairRole.STANDARD,
            cc_pair_id=20,
            owner=None,
            connector_id=2,
            access_type=AccessType.PUBLIC,
        )
    ]

    selection = select_check_targets(MagicMock(), _user(), ["doc"])

    assert selection.targets == {}
    assert selection.ungranted == set()
    get_window.assert_not_called()
