from collections.abc import Generator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, Table, func, select, text
from sqlalchemy.orm import Session

from onyx.background.celery.tasks.oauth_provider import tasks
from onyx.db import oauth_provider
from onyx.db.models import OAuthProviderClient, OAuthProviderGrant, OAuthProviderToken
from onyx.db.oauth_provider import (
    delete_expired_oauth_provider_grants__no_commit,
    delete_idle_oauth_provider_clients__no_commit,
    get_oauth_provider_client,
    record_oauth_provider_client_use,
)

_NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
_RESOURCE = "https://onyx.example.com/mcp/"


@pytest.fixture
def oauth_cleanup_engine(migration_database: Engine) -> Engine:
    with migration_database.begin() as connection:
        connection.execute(text('CREATE TABLE public."user" (id UUID PRIMARY KEY)'))
        for table in (
            OAuthProviderClient.__table__,
            OAuthProviderGrant.__table__,
            OAuthProviderToken.__table__,
        ):
            assert isinstance(table, Table)
            table.create(connection)
    return migration_database


@pytest.fixture
def catalog_session(
    oauth_cleanup_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> Generator[None, None, None]:
    @contextmanager
    def get_test_catalog_session() -> Generator[Session, None, None]:
        with Session(oauth_cleanup_engine) as session:
            yield session

    monkeypatch.setattr(oauth_provider, "get_catalog_session", get_test_catalog_session)
    yield


def _token_hash() -> str:
    return f"{uuid4().hex}{uuid4().hex}"


def _insert_user(session: Session) -> UUID:
    user_id = uuid4()
    session.execute(
        text('INSERT INTO public."user" (id) VALUES (:user_id)'),
        {"user_id": user_id},
    )
    return user_id


def _add_grant(
    session: Session,
    *,
    expires_at: datetime,
    client_id: str | None = None,
    created_at: datetime | None = None,
) -> OAuthProviderGrant:
    grant = OAuthProviderGrant(
        user_id=_insert_user(session),
        client_id=client_id or f"cleanup-client-{uuid4().hex}",
        client_name="Cleanup test client",
        resource=_RESOURCE,
        scopes=["read:search"],
        created_at=created_at or expires_at - timedelta(days=30),
        expires_at=expires_at,
    )
    session.add(grant)
    session.flush()
    return grant


def _add_token(
    session: Session,
    grant: OAuthProviderGrant,
    *,
    expires_at: datetime,
    kind: str = "access",
    consumed_at: datetime | None = None,
) -> str:
    token_hash = _token_hash()
    session.add(
        OAuthProviderToken(
            token_hash=token_hash,
            grant_id=grant.id,
            kind=kind,
            expires_at=expires_at,
            consumed_at=consumed_at,
        )
    )
    session.flush()
    return token_hash


def _add_client(
    session: Session,
    *,
    last_used_at: datetime,
    client_id: str | None = None,
    awaiting_grant: bool = False,
) -> str:
    stored_client_id = client_id or f"cleanup-client-{uuid4().hex}"
    session.add(
        OAuthProviderClient(
            client_id=stored_client_id,
            client_metadata={
                "client_id": stored_client_id,
                "redirect_uris": ["http://127.0.0.1:6274/oauth/callback"],
                "token_endpoint_auth_method": "none",
            },
            created_at=last_used_at,
            last_used_at=last_used_at,
            awaiting_grant=awaiting_grant,
        )
    )
    session.flush()
    return stored_client_id


def test_expired_grant_cleanup_cascades_to_tokens(
    oauth_cleanup_engine: Engine,
) -> None:
    with Session(oauth_cleanup_engine) as session:
        expired = _add_grant(session, expires_at=_NOW - timedelta(seconds=1))
        _add_token(session, expired, expires_at=_NOW - timedelta(minutes=15))
        _add_token(
            session,
            expired,
            kind="refresh",
            expires_at=expired.expires_at,
            consumed_at=_NOW - timedelta(days=1),
        )
        live = _add_grant(session, expires_at=_NOW + timedelta(days=1))
        live_access = _add_token(session, live, expires_at=_NOW + timedelta(minutes=5))
        consumed_refresh = _add_token(
            session,
            live,
            kind="refresh",
            expires_at=live.expires_at,
            consumed_at=_NOW - timedelta(hours=1),
        )
        session.commit()

        # A grant without refresh tokens expires after 15 minutes. Cleanup keeps
        # it for the grant lifetime, so the per-user client limit counts it.
        short = _add_grant(
            session,
            expires_at=_NOW - timedelta(days=1),
            created_at=_NOW - timedelta(days=1, minutes=15),
        )
        session.commit()

        assert delete_expired_oauth_provider_grants__no_commit(session, now=_NOW) == 1
        session.commit()

        assert set(session.scalars(select(OAuthProviderGrant.id))) == {
            live.id,
            short.id,
        }
        assert set(session.scalars(select(OAuthProviderToken.token_hash))) == {
            live_access,
            consumed_refresh,
        }


def test_idle_client_cleanup_keeps_recent_clients(
    oauth_cleanup_engine: Engine,
) -> None:
    with Session(oauth_cleanup_engine) as session:
        stale_id = _add_client(session, last_used_at=_NOW - timedelta(days=91))
        recent_id = _add_client(session, last_used_at=_NOW - timedelta(days=89))
        session.commit()

        assert delete_idle_oauth_provider_clients__no_commit(session, now=_NOW) == 1
        session.commit()

        assert session.get(OAuthProviderClient, stale_id) is None
        assert session.get(OAuthProviderClient, recent_id) is not None


def test_client_cleanup_deletes_ungranted_clients_after_a_day(
    oauth_cleanup_engine: Engine,
) -> None:
    with Session(oauth_cleanup_engine) as session:
        stale_id = _add_client(
            session, last_used_at=_NOW - timedelta(hours=25), awaiting_grant=True
        )
        recent_id = _add_client(
            session, last_used_at=_NOW - timedelta(hours=23), awaiting_grant=True
        )
        # Rows registered before awaiting_grant existed can have equal timestamps.
        granted_id = _add_client(session, last_used_at=_NOW - timedelta(hours=25))
        session.commit()

        assert delete_idle_oauth_provider_clients__no_commit(session, now=_NOW) == 1
        session.commit()

        assert session.get(OAuthProviderClient, stale_id) is None
        assert session.get(OAuthProviderClient, recent_id) is not None
        assert session.get(OAuthProviderClient, granted_id) is not None


def test_tasks_commit_cleanup_and_repeat_safely(
    oauth_cleanup_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    @contextmanager
    def cleanup_session() -> Generator[Session, None, None]:
        with Session(oauth_cleanup_engine) as session:
            yield session

    monkeypatch.setattr(tasks, "get_session_with_current_tenant", cleanup_session)
    monkeypatch.setattr(tasks, "get_catalog_session", cleanup_session)
    with Session(oauth_cleanup_engine) as setup:
        expired = datetime.now(timezone.utc) - timedelta(days=91)
        grant = _add_grant(setup, expires_at=expired)
        _add_token(setup, grant, expires_at=expired)
        _add_client(setup, last_used_at=expired)
        setup.commit()

    for _ in range(2):
        tasks.cleanup_oauth_provider_grants.run(tenant_id="public")
        tasks.cleanup_oauth_provider_clients.run()

    with Session(oauth_cleanup_engine) as session:
        for model in (OAuthProviderToken, OAuthProviderGrant, OAuthProviderClient):
            assert session.scalar(select(func.count()).select_from(model)) == 0


@pytest.mark.usefixtures("catalog_session")
def test_client_lookup_does_not_keep_an_idle_client(
    oauth_cleanup_engine: Engine,
) -> None:
    stale_at = datetime.now(timezone.utc) - timedelta(days=91)
    with Session(oauth_cleanup_engine) as session:
        client_id = _add_client(session, last_used_at=stale_at)
        session.commit()

    # Anyone can look up a client through /authorize without a grant.
    assert get_oauth_provider_client(client_id) is not None

    with Session(oauth_cleanup_engine) as session:
        assert (
            delete_idle_oauth_provider_clients__no_commit(
                session, now=datetime.now(timezone.utc)
            )
            == 1
        )
        session.commit()


@pytest.mark.usefixtures("catalog_session")
def test_recording_client_use_clears_awaiting_grant_and_keeps_the_client(
    oauth_cleanup_engine: Engine,
) -> None:
    stale_at = datetime.now(timezone.utc) - timedelta(days=91)
    with Session(oauth_cleanup_engine) as session:
        client_id = _add_client(session, last_used_at=stale_at, awaiting_grant=True)
        session.commit()

    record_oauth_provider_client_use(client_id)

    with Session(oauth_cleanup_engine) as session:
        stored = session.get(OAuthProviderClient, client_id)
        assert stored is not None
        assert not stored.awaiting_grant
        assert stored.last_used_at > stale_at
        assert (
            delete_idle_oauth_provider_clients__no_commit(
                session, now=datetime.now(timezone.utc)
            )
            == 0
        )
