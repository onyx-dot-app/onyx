"""External-dependency-unit tests for `IdentityResolver`.

Unit tests stub `Session.scalar`; this file exercises the real ORM
queries against Postgres so a schema-level regression (column rename,
enum drift, ordering change) actually fails the test.
"""

from collections.abc import Generator
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete
from sqlalchemy.orm import Session

from onyx.db.chat import create_chat_session, delete_chat_session
from onyx.db.models import Sandbox, User
from onyx.sandbox_proxy.sandbox_identity.models import SandboxIdentity
from onyx.sandbox_proxy.sandbox_identity.resolution import IdentityResolver
from shared_configs.contextvars import POSTGRES_DEFAULT_SCHEMA
from tests.external_dependency_unit.conftest import MakeTestUser, create_test_user
from tests.unit.sandbox_proxy.conftest import StaticLookup


def _resolver_with(identity: SandboxIdentity | None) -> IdentityResolver:
    return IdentityResolver(ip_lookup=StaticLookup.single(identity))


@pytest.fixture
def seeded_sandbox(
    db_session: Session,
    make_test_user: MakeTestUser,
    tenant_context: None,  # noqa: ARG001
) -> Generator[tuple[UUID, UUID], None, None]:
    """Sandbox owned by a fresh user. Yields (sandbox_id, user_id)."""
    user = make_test_user("identity_resolver")

    sandbox = Sandbox(id=uuid4(), user_id=user.id)
    db_session.add(sandbox)
    db_session.commit()

    try:
        yield sandbox.id, user.id
    finally:
        db_session.rollback()
        db_session.execute(delete(Sandbox).where(Sandbox.id == sandbox.id))
        db_session.commit()


def _identity_for(sandbox_id: UUID) -> SandboxIdentity:
    return SandboxIdentity(
        sandbox_id=sandbox_id,
        tenant_id=POSTGRES_DEFAULT_SCHEMA,
        sandbox_name="sandbox-xxxx",
        sandbox_ip="10.0.0.1",
    )


# ---------------------------------------------------------------------------
# resolve_sandbox — pod IP → user/tenant (no session lookup)
# ---------------------------------------------------------------------------


def test_resolve_sandbox_returns_owner_for_known_pod(
    seeded_sandbox: tuple[UUID, UUID],
) -> None:
    sandbox_id, user_id = seeded_sandbox
    sandbox = _resolver_with(_identity_for(sandbox_id)).resolve_sandbox("10.0.0.1")

    assert sandbox is not None
    assert sandbox.sandbox_id == sandbox_id
    assert sandbox.user_id == user_id
    assert sandbox.tenant_id == POSTGRES_DEFAULT_SCHEMA


def test_resolve_sandbox_returns_none_when_sandbox_row_missing() -> None:
    sandbox = _resolver_with(_identity_for(uuid4())).resolve_sandbox("10.0.0.1")
    assert sandbox is None


def test_resolve_sandbox_succeeds_without_any_active_session(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> None:
    """Pod identity must resolve even when every session is IDLE.

    Regression for the "npm install gets 403 with no ACTIVE session" bug:
    non-gated egress depends on identity being independent of session liveness.
    """
    user = create_test_user(db_session, "identity_no_session")
    sandbox = Sandbox(id=uuid4(), user_id=user.id)
    db_session.add(sandbox)
    db_session.commit()

    resolved = _resolver_with(_identity_for(sandbox.id)).resolve_sandbox("10.0.0.1")
    assert resolved is not None
    assert resolved.user_id == user.id


# ---------------------------------------------------------------------------
# resolve_chat_session — the tag of a command of a chat
# ---------------------------------------------------------------------------


def test_resolve_chat_session_accepts_only_a_live_chat_of_the_owner(
    db_session: Session,
    seeded_sandbox: tuple[UUID, UUID],
    make_test_user: MakeTestUser,
) -> None:
    sandbox_id, user_id = seeded_sandbox
    resolver = _resolver_with(_identity_for(sandbox_id))
    other_user = make_test_user("identity_resolver_other")
    own = create_chat_session(db_session, "proxy tag", user_id, None).id
    foreign = create_chat_session(db_session, "proxy tag", other_user.id, None).id
    deleted = create_chat_session(db_session, "proxy tag", user_id, None).id
    delete_chat_session(user_id, deleted, db_session)

    def resolve(chat_id: UUID) -> UUID | None:
        return resolver.resolve_chat_session(chat_id, user_id, POSTGRES_DEFAULT_SCHEMA)

    assert resolve(own) == own
    # A chat of a second user, a deleted chat and an unknown id.
    for chat_id in (foreign, deleted, uuid4()):
        assert resolve(chat_id) is None


def test_resolve_chat_session_refuses_a_chat_of_a_deactivated_owner(
    db_session: Session,
    seeded_sandbox: tuple[UUID, UUID],
) -> None:
    sandbox_id, user_id = seeded_sandbox
    resolver = _resolver_with(_identity_for(sandbox_id))
    chat_id = create_chat_session(db_session, "proxy tag", user_id, None).id
    user = db_session.get(User, user_id)
    assert user is not None
    user.is_active = False
    db_session.commit()

    assert (
        resolver.resolve_chat_session(chat_id, user_id, POSTGRES_DEFAULT_SCHEMA) is None
    )


def test_resolve_chat_session_refuses_a_chat_of_an_owner_without_chat_access(
    db_session: Session,
    seeded_sandbox: tuple[UUID, UUID],
) -> None:
    sandbox_id, user_id = seeded_sandbox
    resolver = _resolver_with(_identity_for(sandbox_id))
    chat_id = create_chat_session(db_session, "proxy tag", user_id, None).id
    user = db_session.get(User, user_id)
    assert user is not None
    user.effective_permissions = []
    db_session.commit()

    assert (
        resolver.resolve_chat_session(chat_id, user_id, POSTGRES_DEFAULT_SCHEMA) is None
    )
