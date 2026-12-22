"""Personal index connect flow (F4): who may connect, connect and its
sign-in, the first index request, hide from chat, stop indexing, and the
connection-deletion hook. Rows are committed and deleted after each test."""

from collections.abc import Generator
from dataclasses import dataclass
from typing import Any, ClassVar
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from ee.onyx.db.scim import ScimDAL
from ee.onyx.personal_index.connect import (
    _link_pair__no_commit,
    connect_after_sign_in,
    connect_template,
    list_member_templates,
    on_connection_deleting__no_commit,
    set_hidden_from_chat,
    stop_indexing__no_commit,
)
from ee.onyx.server.personal_index.models import MemberTemplate, MemberTemplateState
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import (
    AccessType,
    AccountType,
    CCPairRole,
    ConnectorCredentialPairStatus,
    IndexingMode,
    IntegrationAuthMode,
    IntegrationConnectionStatus,
    PluginInstallationPolicy,
)
from onyx.db.integration_connection import get_connection
from onyx.db.models import (
    Connector,
    ConnectorCredentialPair,
    Credential,
    DocumentSet,
    DocumentSet__Connector,
    Integration,
    IntegrationConnection,
    Persona,
    Persona__DocumentSet,
    User,
    User__UserGroup,
    UserGroup,
)
from onyx.db.user_preferences import deactivate_user, deactivate_user__no_commit
from onyx.db.users import delete_user_from_db__no_commit
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.access import set_member_on__no_commit
from tests.external_dependency_unit.personal_index.pi_fixtures import (
    FakeRecheckConnector,
    create_oauth_integration,
    create_template,
    create_user_connection,
    delete_integration_rows,
    user_token,
)

_CONNECT = "ee.onyx.personal_index.connect"
_READONLY = "https://pi.example/auth/files.readonly"
_FULL = "https://pi.example/auth/files"


class ScopedRecheckConnector(FakeRecheckConnector):
    """Needs a read scope, which the full scope covers."""

    personal_index_scopes: ClassVar[tuple[str, ...]] = (_READONLY,)

    @classmethod
    def personal_index_scope_covers(cls, granted: str, needed: str) -> bool:
        return granted == needed or (granted == _FULL and needed == _READONLY)


@dataclass
class Rows:
    integration: Integration
    alice: User
    bob: User
    group: UserGroup


def _user(db_session: Session, prefix: str) -> User:
    user = User(
        id=uuid4(),
        email=f"{prefix}_{uuid4().hex[:8]}@example.com",
        hashed_password="unused",
        is_active=True,
        is_superuser=False,
        is_verified=True,
        account_type=AccountType.STANDARD,
    )
    db_session.add(user)
    return user


@pytest.fixture
def rows(db_session: Session) -> Generator[Rows, None, None]:
    db_session.rollback()
    integration = create_oauth_integration(db_session)
    integration.installation_policy = PluginInstallationPolicy.AVAILABLE
    group = UserGroup(name=f"pi-tc-{uuid4().hex[:8]}")
    db_session.add(group)
    created = Rows(
        integration=integration,
        alice=_user(db_session, "pi_tc_alice"),
        bob=_user(db_session, "pi_tc_bob"),
        group=group,
    )
    db_session.commit()
    user_ids = [created.alice.id, created.bob.id]
    try:
        with (
            patch(
                f"{_CONNECT}.identify_connector_class",
                return_value=ScopedRecheckConnector,
            ),
            patch(f"{_CONNECT}.client_app") as client_app,
        ):
            client_app.send_task = MagicMock()
            yield created
    finally:
        db_session.rollback()
        db_session.execute(
            delete(User__UserGroup).where(User__UserGroup.user_group_id == group.id)
        )
        db_session.execute(delete(UserGroup).where(UserGroup.id == group.id))
        db_session.commit()
        delete_integration_rows(db_session, integration.id)
        db_session.execute(
            delete(User).where(
                User.id.in_(user_ids)  # ty: ignore[unresolved-attribute]
            )
        )
        db_session.commit()


def _template(db_session: Session, rows: Rows, **kwargs: Any) -> Connector:
    template = create_template(db_session, rows.integration.id, **kwargs)
    db_session.commit()
    return template


def _connection(
    db_session: Session, rows: Rows, user: User, scopes: list[str] | None
) -> IntegrationConnection:
    connection = create_user_connection(
        db_session,
        rows.integration.id,
        user.id,
        access_token=user_token(user.email),
        scopes=scopes,
    )
    db_session.commit()
    return connection


def _listed(
    db_session: Session, rows: Rows, user: User, persona_id: int | None = None
) -> list[MemberTemplate]:
    """The member list, limited to this test's integration: other tests may
    run at the same time."""
    return [
        item
        for item in list_member_templates(db_session, user, persona_id)
        if item.integration_id == rows.integration.id
    ]


def _pair(db_session: Session, cc_pair_id: int) -> ConnectorCredentialPair:
    db_session.expire_all()
    return db_session.scalars(
        select(ConnectorCredentialPair).where(ConnectorCredentialPair.id == cc_pair_id)
    ).one()


def test_connect_creates_the_user_pair_and_requests_an_update(
    db_session: Session, rows: Rows
) -> None:
    template = _template(db_session, rows)
    connection = _connection(db_session, rows, rows.alice, [_READONLY])

    response = connect_template(
        db_session, rows.alice, template.id, None, token_may_manage=True
    )

    assert response.state == "connected"
    assert response.cc_pair_id is not None
    cc_pair = _pair(db_session, response.cc_pair_id)
    assert cc_pair.role == CCPairRole.USER
    assert cc_pair.access_type == AccessType.PERSONAL
    assert cc_pair.creator_id == rows.alice.id
    # The pre-download gate needs the first attempt to be an UPDATE (F5).
    assert cc_pair.indexing_trigger == IndexingMode.UPDATE
    credential = db_session.get(Credential, cc_pair.credential_id)
    assert credential is not None
    assert credential.credential_json is None
    assert credential.source == template.source
    assert credential.integration_connection_id == connection.id

    again = connect_template(
        db_session, rows.alice, template.id, None, token_may_manage=True
    )
    assert again.cc_pair_id == response.cc_pair_id


def test_connect_without_a_connection_starts_a_sign_in(
    db_session: Session, rows: Rows
) -> None:
    template = _template(db_session, rows)

    with patch(
        f"{_CONNECT}.start_integration_oauth", return_value="https://sign.in"
    ) as start:
        response = connect_template(
            db_session, rows.alice, template.id, "/chat", token_may_manage=False
        )

    assert response.state == "sign_in_required"
    assert response.authorization_url == "https://sign.in"
    assert start.call_args.kwargs["extra_scopes"] == [_READONLY]
    assert start.call_args.kwargs["personal_index_connector_id"] == template.id
    assert start.call_args.args[3] == "/chat"
    # The API-token scope cap reaches the sign-in.
    assert start.call_args.kwargs["token_may_manage"] is False


def test_connect_asks_only_for_scopes_that_no_grant_covers(
    db_session: Session, rows: Rows
) -> None:
    template = _template(db_session, rows)
    _connection(db_session, rows, rows.alice, ["openid"])
    _connection(db_session, rows, rows.bob, ["openid", _FULL])

    with patch(f"{_CONNECT}.start_integration_oauth", return_value="u") as start:
        missing = connect_template(
            db_session, rows.alice, template.id, None, token_may_manage=True
        )
    assert missing.state == "sign_in_required"
    assert start.call_args.kwargs["extra_scopes"] == [_READONLY]

    # The broader scope covers the needed one: no new sign-in.
    covered = connect_template(
        db_session, rows.bob, template.id, None, token_may_manage=True
    )
    assert covered.state == "connected"


def test_connect_needs_the_template_open_to_the_user(
    db_session: Session, rows: Rows
) -> None:
    template = _template(
        db_session, rows, connect_public=False, group_ids=[rows.group.id]
    )
    _connection(db_session, rows, rows.alice, [_READONLY])

    with pytest.raises(OnyxError) as exc:
        connect_template(
            db_session, rows.alice, template.id, None, token_may_manage=True
        )
    assert exc.value.error_code == OnyxErrorCode.CONNECTOR_NOT_FOUND
    assert _listed(db_session, rows, rows.alice) == []

    db_session.add(User__UserGroup(user_group_id=rows.group.id, user_id=rows.alice.id))
    db_session.commit()
    assert connect_template(
        db_session, rows.alice, template.id, None, token_may_manage=True
    ).cc_pair_id

    template.connect_enabled = False
    db_session.commit()
    with pytest.raises(OnyxError):
        connect_template(
            db_session, rows.alice, template.id, None, token_may_manage=True
        )
    # The user still sees the pair she made, to stop indexing it.
    listed = _listed(db_session, rows, rows.alice)
    assert [item.connector_id for item in listed] == [template.id]


def test_connect_needs_access_to_the_integration(
    db_session: Session, rows: Rows
) -> None:
    template = _template(db_session, rows)
    rows.integration.installation_policy = PluginInstallationPolicy.NOT_AVAILABLE
    db_session.commit()
    _connection(db_session, rows, rows.alice, [_READONLY])

    with pytest.raises(OnyxError) as exc:
        connect_template(
            db_session, rows.alice, template.id, None, token_may_manage=True
        )
    assert exc.value.error_code == OnyxErrorCode.CONNECTOR_NOT_FOUND


def test_member_states(db_session: Session, rows: Rows) -> None:
    template = _template(db_session, rows)
    (listed,) = _listed(db_session, rows, rows.alice)
    assert listed.state == MemberTemplateState.NOT_CONNECTED
    assert listed.integration_name == rows.integration.name

    connection = _connection(db_session, rows, rows.alice, [_READONLY])
    connect_template(db_session, rows.alice, template.id, None, token_may_manage=True)
    (listed,) = _listed(db_session, rows, rows.alice)
    assert listed.state == MemberTemplateState.INDEXING

    connection.status = IntegrationConnectionStatus.NEEDS_RECONNECT
    db_session.commit()
    (listed,) = _listed(db_session, rows, rows.alice)
    assert listed.state == MemberTemplateState.NEEDS_RECONNECT


def test_hide_from_chat(db_session: Session, rows: Rows) -> None:
    template = _template(db_session, rows)
    _connection(db_session, rows, rows.alice, [_READONLY])
    cc_pair_id = connect_template(
        db_session, rows.alice, template.id, None, token_may_manage=True
    ).cc_pair_id
    assert cc_pair_id is not None

    hidden = set_hidden_from_chat(db_session, rows.alice, template.id, True)
    assert hidden.hidden_from_chat is True
    assert _pair(db_session, cc_pair_id).hidden_from_chat is True

    with pytest.raises(OnyxError):
        set_hidden_from_chat(db_session, rows.bob, template.id, True)


def test_stop_indexing_then_connect_again(db_session: Session, rows: Rows) -> None:
    template = _template(db_session, rows)
    _connection(db_session, rows, rows.alice, [_READONLY])
    first = connect_template(
        db_session, rows.alice, template.id, None, token_may_manage=True
    ).cc_pair_id
    assert first is not None

    assert stop_indexing__no_commit(db_session, "public", rows.alice, template.id)
    db_session.commit()
    assert _pair(db_session, first).status == ConnectorCredentialPairStatus.DELETING
    # The sign-in stays.
    assert get_connection(db_session, rows.integration.id, rows.alice.id) is not None
    assert not stop_indexing__no_commit(db_session, "public", rows.alice, template.id)

    second = connect_template(
        db_session, rows.alice, template.id, None, token_may_manage=True
    ).cc_pair_id
    assert second is not None and second != first


def test_disconnect_sets_the_user_pairs_to_deleting(
    db_session: Session, rows: Rows
) -> None:
    template = _template(db_session, rows)
    _connection(db_session, rows, rows.alice, [_READONLY])
    _connection(db_session, rows, rows.bob, [_READONLY])
    alice_pair = connect_template(
        db_session, rows.alice, template.id, None, token_may_manage=True
    ).cc_pair_id
    bob_pair = connect_template(
        db_session, rows.bob, template.id, None, token_may_manage=True
    ).cc_pair_id
    assert alice_pair is not None and bob_pair is not None

    set_member_on__no_commit(rows.alice.id, rows.integration, False, db_session)
    db_session.commit()

    assert (
        _pair(db_session, alice_pair).status == ConnectorCredentialPairStatus.DELETING
    )
    assert _pair(db_session, bob_pair).status != ConnectorCredentialPairStatus.DELETING
    assert get_connection(db_session, rows.integration.id, rows.alice.id) is None


def test_deactivation_sets_the_user_pairs_to_deleting(
    db_session: Session, rows: Rows
) -> None:
    template = _template(db_session, rows)
    _connection(db_session, rows, rows.alice, [_READONLY])
    cc_pair_id = connect_template(
        db_session, rows.alice, template.id, None, token_may_manage=True
    ).cc_pair_id
    assert cc_pair_id is not None

    deactivate_user(rows.alice, db_session)

    assert (
        _pair(db_session, cc_pair_id).status == ConnectorCredentialPairStatus.DELETING
    )


def test_hook_without_pairs_does_nothing(db_session: Session, rows: Rows) -> None:
    on_connection_deleting__no_commit(db_session, rows.integration.id, rows.alice.id)
    db_session.rollback()


def test_reconnect_relinks_the_pair(db_session: Session, rows: Rows) -> None:
    template = _template(db_session, rows)
    old = _connection(db_session, rows, rows.alice, [_READONLY])
    cc_pair_id = connect_template(
        db_session, rows.alice, template.id, None, token_may_manage=True
    ).cc_pair_id
    assert cc_pair_id is not None
    # A failed sign-in deletes the connection without the hook: the pair stays
    # and its credential loses the link.
    db_session.delete(old)
    pair = _pair(db_session, cc_pair_id)
    pair.status = ConnectorCredentialPairStatus.INVALID
    db_session.commit()

    new = _connection(db_session, rows, rows.alice, [_READONLY])
    connect_after_sign_in(db_session, rows.alice, template.id)

    pair = _pair(db_session, cc_pair_id)
    assert pair.status == ConnectorCredentialPairStatus.ACTIVE
    credential = db_session.get(Credential, pair.credential_id)
    assert credential is not None
    assert credential.integration_connection_id == new.id


def test_reconnect_of_an_invalid_pair_starts_a_sign_in(
    db_session: Session, rows: Rows
) -> None:
    """Indexing refused the token: the connection is still CONNECTED with
    the scopes, but Connect must not link the same token again."""
    template = _template(db_session, rows)
    _connection(db_session, rows, rows.alice, [_READONLY])
    cc_pair_id = connect_template(
        db_session, rows.alice, template.id, None, token_may_manage=True
    ).cc_pair_id
    assert cc_pair_id is not None
    _pair(db_session, cc_pair_id).status = ConnectorCredentialPairStatus.INVALID
    db_session.commit()

    with patch(f"{_CONNECT}.start_integration_oauth", return_value="u") as start:
        response = connect_template(
            db_session, rows.alice, template.id, None, token_may_manage=True
        )

    assert response.state == "sign_in_required"
    assert start.call_args.kwargs["extra_scopes"] == [_READONLY]
    assert _pair(db_session, cc_pair_id).status == ConnectorCredentialPairStatus.INVALID
    connect_after_sign_in(db_session, rows.alice, template.id)
    assert _pair(db_session, cc_pair_id).status == ConnectorCredentialPairStatus.ACTIVE


def test_a_connect_that_finds_the_pair_invalid_under_its_lock_links_nothing(
    db_session: Session, rows: Rows
) -> None:
    """Indexing set the pair INVALID after Connect decided that no sign-in
    was needed. The link must not set the refused token back to ACTIVE."""
    template = _template(db_session, rows)
    connection = _connection(db_session, rows, rows.alice, [_READONLY])
    cc_pair_id = connect_template(
        db_session, rows.alice, template.id, None, token_may_manage=True
    ).cc_pair_id
    assert cc_pair_id is not None
    _pair(db_session, cc_pair_id).status = ConnectorCredentialPairStatus.INVALID
    db_session.commit()

    with pytest.raises(OnyxError) as error:
        _link_pair__no_commit(
            db_session, rows.alice, template.id, connection, after_sign_in=False
        )

    assert error.value.error_code == OnyxErrorCode.CONFLICT
    db_session.rollback()
    assert _pair(db_session, cc_pair_id).status == ConnectorCredentialPairStatus.INVALID


def _persona(db_session: Session, owner: User) -> Persona:
    persona = Persona(
        name=f"pi-tc-{uuid4().hex[:8]}",
        description="",
        is_public=True,
        user_id=owner.id,
    )
    db_session.add(persona)
    db_session.commit()
    return persona


def test_member_list_for_an_agent(db_session: Session, rows: Rows) -> None:
    template = _template(db_session, rows)
    other_source = _template(db_session, rows)
    unrestricted = _persona(db_session, rows.alice)
    restricted = _persona(db_session, rows.alice)
    document_set = DocumentSet(name=f"pi-tc-{uuid4().hex[:8]}", description="")
    db_session.add(document_set)
    db_session.flush()
    db_session.add(
        DocumentSet__Connector(
            document_set_id=document_set.id, connector_id=other_source.id
        )
    )
    restricted.document_sets = [document_set]
    db_session.commit()
    try:
        listed = _listed(db_session, rows, rows.alice, persona_id=unrestricted.id)
        assert {item.connector_id for item in listed} == {
            template.id,
            other_source.id,
        }
        listed = _listed(db_session, rows, rows.alice, persona_id=restricted.id)
        assert [item.connector_id for item in listed] == [other_source.id]

        _connection(db_session, rows, rows.alice, [_READONLY])
        connect_template(
            db_session, rows.alice, template.id, None, token_may_manage=True
        )
        listed = _listed(db_session, rows, rows.alice, persona_id=unrestricted.id)
        assert [item.connector_id for item in listed] == [other_source.id]
    finally:
        db_session.rollback()
        db_session.execute(
            delete(Persona__DocumentSet).where(
                Persona__DocumentSet.document_set_id == document_set.id
            )
        )
        db_session.execute(
            delete(DocumentSet__Connector).where(
                DocumentSet__Connector.document_set_id == document_set.id
            )
        )
        db_session.execute(
            delete(Persona).where(Persona.id.in_([unrestricted.id, restricted.id]))
        )
        db_session.execute(delete(DocumentSet).where(DocumentSet.id == document_set.id))
        db_session.commit()


def test_first_index_never_downgrades_a_reindex(
    db_session: Session, rows: Rows
) -> None:
    template = _template(db_session, rows)
    _connection(db_session, rows, rows.alice, [_READONLY])
    cc_pair_id = connect_template(
        db_session, rows.alice, template.id, None, token_may_manage=True
    ).cc_pair_id
    assert cc_pair_id is not None
    pair = _pair(db_session, cc_pair_id)
    pair.indexing_trigger = IndexingMode.REINDEX
    db_session.commit()

    connect_template(db_session, rows.alice, template.id, None, token_may_manage=True)
    assert _pair(db_session, cc_pair_id).indexing_trigger == IndexingMode.REINDEX


def test_deactivation_deletes_pairs_whose_connection_is_gone(
    db_session: Session, rows: Rows
) -> None:
    template = _template(db_session, rows)
    connection = _connection(db_session, rows, rows.alice, [_READONLY])
    cc_pair_id = connect_template(
        db_session, rows.alice, template.id, None, token_may_manage=True
    ).cc_pair_id
    assert cc_pair_id is not None
    # A failed sign-in deleted the connection: the credential has no link.
    db_session.delete(connection)
    db_session.commit()

    deactivate_user(rows.alice, db_session)

    assert (
        _pair(db_session, cc_pair_id).status == ConnectorCredentialPairStatus.DELETING
    )


def test_scim_deactivation_deletes_the_user_pairs(
    db_session: Session, rows: Rows
) -> None:
    template = _template(db_session, rows)
    _connection(db_session, rows, rows.alice, [_READONLY])
    cc_pair_id = connect_template(
        db_session, rows.alice, template.id, None, token_may_manage=True
    ).cc_pair_id
    assert cc_pair_id is not None

    ScimDAL(db_session).deactivate_user(rows.alice)
    db_session.commit()

    assert (
        _pair(db_session, cc_pair_id).status == ConnectorCredentialPairStatus.DELETING
    )
    assert get_connection(db_session, rows.integration.id, rows.alice.id) is None
    db_session.refresh(rows.alice)
    assert rows.alice.is_active is False


def test_connect_refuses_an_organization_sign_in(
    db_session: Session, rows: Rows
) -> None:
    template = _template(db_session, rows)
    rows.integration.auth_mode = IntegrationAuthMode.SHARED
    db_session.commit()

    with (
        patch(f"{_CONNECT}.start_integration_oauth") as start,
        pytest.raises(OnyxError) as exc,
    ):
        connect_template(
            db_session, rows.alice, template.id, None, token_may_manage=True
        )
    assert exc.value.error_code == OnyxErrorCode.INVALID_INPUT
    start.assert_not_called()


def _alice_with_a_pair(db_session: Session, rows: Rows) -> int:
    template = _template(db_session, rows)
    _connection(db_session, rows, rows.alice, [_READONLY])
    cc_pair_id = connect_template(
        db_session, rows.alice, template.id, None, token_may_manage=True
    ).cc_pair_id
    assert cc_pair_id is not None
    return cc_pair_id


@pytest.mark.parametrize("path", ["scim_deactivate", "disconnect", "user_delete"])
def test_the_no_commit_paths_do_not_commit(
    db_session: Session, rows: Rows, path: str
) -> None:
    """The hooks run inside the caller's transaction: a rollback leaves the
    user, the pair and the connection as they were."""
    cc_pair_id = _alice_with_a_pair(db_session, rows)

    if path == "scim_deactivate":
        ScimDAL(db_session).deactivate_user(rows.alice)
    elif path == "disconnect":
        set_member_on__no_commit(rows.alice.id, rows.integration, False, db_session)
    else:
        delete_user_from_db__no_commit(rows.alice, db_session)
    db_session.rollback()

    db_session.expire_all()
    assert (
        _pair(db_session, cc_pair_id).status != ConnectorCredentialPairStatus.DELETING
    )
    assert get_connection(db_session, rows.integration.id, rows.alice.id) is not None
    alice = db_session.get(User, rows.alice.id)
    assert alice is not None and alice.is_active is True


def test_disconnect_waits_for_a_connect_that_is_linking_a_pair(
    db_session: Session, rows: Rows
) -> None:
    """A connect holds the user's connection row until it commits, and a
    Disconnect locks that row before it lists the pairs. So the Disconnect
    waits and then sees the new pair, instead of missing it and deleting the
    connection under a live pair."""
    template = _template(db_session, rows)
    connection = _connection(db_session, rows, rows.alice, [_READONLY])

    _link_pair__no_commit(
        db_session, rows.alice, template.id, connection, after_sign_in=False
    )
    try:
        with get_session_with_current_tenant() as other:
            other.execute(text("SET LOCAL lock_timeout = '300ms'"))
            with pytest.raises(OperationalError):
                on_connection_deleting__no_commit(
                    other, rows.integration.id, rows.alice.id
                )
            other.rollback()
    finally:
        db_session.rollback()


def test_connect_refuses_a_connection_deleted_before_the_link(
    db_session: Session, rows: Rows
) -> None:
    template = _template(db_session, rows)
    connection = _connection(db_session, rows, rows.alice, [_READONLY])
    db_session.execute(
        delete(IntegrationConnection).where(IntegrationConnection.id == connection.id)
    )

    with pytest.raises(OnyxError) as error:
        _link_pair__no_commit(
            db_session, rows.alice, template.id, connection, after_sign_in=False
        )

    assert error.value.error_code == OnyxErrorCode.CONFLICT
    db_session.rollback()


def test_user_delete_sets_the_user_pairs_to_deleting(
    db_session: Session, rows: Rows
) -> None:
    cc_pair_id = _alice_with_a_pair(db_session, rows)
    credential_id = _pair(db_session, cc_pair_id).credential_id

    delete_user_from_db__no_commit(rows.alice, db_session)
    db_session.commit()

    pair = _pair(db_session, cc_pair_id)
    assert pair.status == ConnectorCredentialPairStatus.DELETING
    # The deletion task deletes the credential with the pair.
    assert db_session.get(Credential, credential_id) is not None


def test_an_inactive_users_connect_is_refused(db_session: Session, rows: Rows) -> None:
    """A deactivation that commits before a connect takes the user row: the
    connect finds an inactive user and writes no credential and no pair."""
    template = _template(db_session, rows)
    _connection(db_session, rows, rows.alice, [_READONLY])
    rows.alice.is_active = False
    db_session.commit()

    with pytest.raises(OnyxError) as error:
        connect_template(
            db_session, rows.alice, template.id, None, token_may_manage=True
        )
    db_session.rollback()

    assert error.value.error_code == OnyxErrorCode.UNAUTHORIZED
    assert (
        db_session.scalars(
            select(ConnectorCredentialPair).where(
                ConnectorCredentialPair.connector_id == template.id
            )
        ).all()
        == []
    )
    assert (
        db_session.scalars(
            select(Credential).where(Credential.user_id == rows.alice.id)
        ).all()
        == []
    )


def test_a_connect_waits_for_a_deactivation_that_holds_the_user_row(
    db_session: Session, rows: Rows
) -> None:
    """Lock order: user row, connections, template, pairs. A deactivation
    that has not committed holds the user row, so a connect waits for it
    (and then sees an inactive user) instead of adding a pair that the
    deactivation did not list."""
    template = _template(db_session, rows)
    _connection(db_session, rows, rows.alice, [_READONLY])

    deactivate_user__no_commit(rows.alice, db_session)
    try:
        with get_session_with_current_tenant() as other:
            other.execute(text("SET LOCAL lock_timeout = '300ms'"))
            alice = other.get(User, rows.alice.id)
            assert alice is not None
            connection = get_connection(other, rows.integration.id, rows.alice.id)
            assert connection is not None
            with pytest.raises(OperationalError):
                _link_pair__no_commit(
                    other, alice, template.id, connection, after_sign_in=False
                )
            other.rollback()
    finally:
        db_session.rollback()
