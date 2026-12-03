"""Pairing a connector with a credential validates it against the source, which
can take minutes. The request's database transaction must end before the
source is called, and the validation has a time limit.

On multi-tenant, a request session is bound to one checked-out Connection, so
a transaction left open across the validation keeps the connection and its
snapshot for as long as the source takes. The tests patch MULTI_TENANT on so
the session factory takes that branch.
"""

import threading
import time
from collections.abc import Callable, Generator
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import Engine, delete, select, text
from sqlalchemy.orm import Session

from onyx.configs.app_configs import REQUEST_TIMEOUT_SECONDS
from onyx.configs.constants import DocumentSource
from onyx.connectors import factory
from onyx.connectors.capability_checks import registry, runner
from onyx.connectors.interfaces import BaseConnector
from onyx.connectors.models import InputType
from onyx.db.credentials import backend_update_credential_json
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import AccessType, CapabilityCheckTrigger
from onyx.db.models import Connector, ConnectorCredentialPair, Credential, User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.documents import cc_pair as cc_pair_api
from onyx.server.documents import connector as connector_api
from onyx.server.documents.models import (
    ConnectorCredentialPairMetadata,
    ConnectorUpdateRequest,
    ConnectorWithCredentialCreateRequest,
)
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from tests.external_dependency_unit.conftest import create_test_user, delete_test_user

# A source with the legacy validation and no credential binding.
_SOURCE = DocumentSource.WEB
_CONFIG = {"base_url": "https://example.com"}
_NAME_PREFIX = f"pairing-txn-{uuid4().hex[:8]}-"

PairingCall = Callable[[Session, User, Credential, str], object]


@pytest.fixture
def owner(db_session: Session) -> Generator[User, None, None]:
    user = create_test_user(db_session, "pairing_txn_owner", is_admin=True)
    yield user
    db_session.rollback()
    credential_ids = select(Credential.id).where(Credential.user_id == user.id)
    pairs = db_session.scalars(
        select(ConnectorCredentialPair).where(
            ConnectorCredentialPair.credential_id.in_(credential_ids)
        )
    ).all()
    for pair in pairs:
        db_session.delete(pair)
    db_session.flush()
    db_session.execute(delete(Connector).where(Connector.name.like(f"{_NAME_PREFIX}%")))
    db_session.execute(delete(Credential).where(Credential.id.in_(credential_ids)))
    delete_test_user(db_session, user)
    db_session.commit()


@pytest.fixture
def credential(db_session: Session, owner: User) -> Credential:
    credential = Credential(source=_SOURCE, credential_json={}, user_id=owner.id)
    db_session.add(credential)
    db_session.commit()
    return credential


@pytest.fixture
def source_probe(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """The connector's settings validation, which calls the source."""
    connector = MagicMock(spec=BaseConnector)
    monkeypatch.setattr(
        factory, "instantiate_connector", MagicMock(return_value=connector)
    )
    monkeypatch.setattr(factory, "INTEGRATION_TESTS_MODE", False)
    monkeypatch.setattr(registry, "has_named_capability_checks", lambda _: False)
    monkeypatch.setattr(cc_pair_api.client_app, "send_task", MagicMock())
    monkeypatch.setattr(connector_api.client_app, "send_task", MagicMock())
    return connector.validate_connector_settings


def _associate(
    db_session: Session, user: User, credential: Credential, name: str
) -> object:
    connector = Connector(
        name=name,
        source=_SOURCE,
        input_type=InputType.LOAD_STATE,
        connector_specific_config=_CONFIG,
        refresh_freq=None,
        prune_freq=None,
        indexing_start=None,
    )
    db_session.add(connector)
    db_session.commit()
    return cc_pair_api.associate_credential_to_connector(
        connector_id=connector.id,
        credential_id=credential.id,
        metadata=ConnectorCredentialPairMetadata(
            name=name, access_type=AccessType.PUBLIC
        ),
        user=user,
        db_session=db_session,
        tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
    )


def _create_with_credential(
    db_session: Session, user: User, credential: Credential, name: str
) -> object:
    return connector_api.create_connector_with_credential(
        ConnectorWithCredentialCreateRequest(
            connector=ConnectorUpdateRequest(
                name=name,
                source=_SOURCE,
                input_type=InputType.LOAD_STATE,
                connector_specific_config=_CONFIG,
                access_type=AccessType.PUBLIC,
            ),
            pairing=ConnectorCredentialPairMetadata(
                name=name, access_type=AccessType.PUBLIC
            ),
            credential_id=credential.id,
        ),
        user=user,
        db_session=db_session,
    )


@pytest.mark.usefixtures("tenant_context")
@pytest.mark.parametrize(
    "pair", [_associate, _create_with_credential], ids=["associate", "create"]
)
def test_no_transaction_is_open_while_the_source_is_called(
    owner: User,
    credential: Credential,
    source_probe: MagicMock,
    isolated_engine: Engine,
    pair: PairingCall,
) -> None:
    states: list[str] = []
    with (
        patch("onyx.db.engine.sql_engine.MULTI_TENANT", True),
        get_session_with_current_tenant() as request_session,
    ):
        backend_pid = request_session.scalar(text("SELECT pg_backend_pid()"))
        request_session.commit()

        def read_request_session_state() -> None:
            with isolated_engine.connect() as observer:
                states.append(
                    observer.scalar(
                        text("SELECT state FROM pg_stat_activity WHERE pid = :pid"),
                        {"pid": backend_pid},
                    )
                )

        source_probe.side_effect = read_request_session_state
        pair(request_session, owner, credential, f"{_NAME_PREFIX}{uuid4().hex[:8]}")

    assert states == ["idle"]


@pytest.mark.usefixtures("tenant_context")
def test_construction_runs_with_no_transaction_open(
    credential: Credential, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Construction can call the source too, for example to refresh a token."""
    open_transactions: list[bool] = []

    def instantiate(*, db_session: Session, **_kwargs: object) -> BaseConnector:
        open_transactions.append(db_session.in_transaction())
        return MagicMock(spec=BaseConnector)

    monkeypatch.setattr(factory, "instantiate_connector", instantiate)

    factory.instantiate_connector_isolated(
        source=_SOURCE,
        input_type=InputType.LOAD_STATE,
        connector_specific_config=_CONFIG,
        credential_id=credential.id,
    )

    assert open_transactions == [False]


@pytest.mark.usefixtures("tenant_context")
def test_a_source_that_does_not_answer_fails_the_pairing_at_the_time_limit(
    db_session: Session,
    owner: User,
    credential: Credential,
    source_probe: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(factory, "REQUEST_TIMEOUT_SECONDS", 0.5)
    release = threading.Event()
    source_probe.side_effect = lambda: release.wait(30)
    workers: list[threading.Thread] = []
    run_with_timeout = factory.run_with_timeout

    def run_recording_the_worker(timeout: float, func: Callable[[], None]) -> None:
        def recorded() -> None:
            workers.append(threading.current_thread())
            func()

        run_with_timeout(timeout, recorded)

    monkeypatch.setattr(factory, "run_with_timeout", run_recording_the_worker)
    name = f"{_NAME_PREFIX}{uuid4().hex[:8]}"

    started = time.monotonic()
    try:
        with pytest.raises(OnyxError) as error:
            _associate(db_session, owner, credential, name)
    finally:
        release.set()
        for worker in workers:
            worker.join(10)
    assert workers
    assert not any(worker.is_alive() for worker in workers)

    assert time.monotonic() - started < 10
    assert error.value.error_code == OnyxErrorCode.INVALID_INPUT
    assert "did not finish validation within 0.5 seconds" in str(error.value)
    assert (
        db_session.scalar(
            select(ConnectorCredentialPair).where(
                ConnectorCredentialPair.credential_id == credential.id
            )
        )
        is None
    )


@pytest.mark.usefixtures("tenant_context")
@pytest.mark.parametrize(
    ("trigger", "time_limit_seconds"),
    [
        (CapabilityCheckTrigger.CC_PAIR_VALIDATION, REQUEST_TIMEOUT_SECONDS),
        (
            CapabilityCheckTrigger.PERM_SYNC_ATTEMPT,
            runner.CAPABILITY_CHECK_TIMEOUT_SECONDS,
        ),
    ],
    ids=["admin_request", "perm_sync_attempt"],
)
def test_the_time_limit_follows_who_waits(
    db_session: Session,
    credential: Credential,
    source_probe: MagicMock,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
    trigger: CapabilityCheckTrigger,
    time_limit_seconds: int,
) -> None:
    """An admin request stops at the request time limit. A background attempt
    has no admin waiting on it, so it gets the capability checks' hang guard."""
    limits: list[float] = []

    def run_with_recorded_limit(timeout: float, func: Callable[[], None]) -> None:
        limits.append(timeout)
        func()

    monkeypatch.setattr(factory, "run_with_timeout", run_with_recorded_limit)
    connector = Connector(
        name=f"{_NAME_PREFIX}{uuid4().hex[:8]}",
        source=_SOURCE,
        input_type=InputType.LOAD_STATE,
        connector_specific_config=_CONFIG,
        refresh_freq=None,
        prune_freq=None,
        indexing_start=None,
    )
    db_session.add(connector)
    db_session.commit()

    factory.validate_ccpair_for_user(
        connector.id,
        credential.id,
        AccessType.PUBLIC,
        db_session,
        trigger=trigger,
        user=None,
    )

    assert limits == [time_limit_seconds]


@pytest.mark.usefixtures("tenant_context")
@pytest.mark.parametrize(
    "probe_error", [None, RuntimeError("source error")], ids=["passed", "failed"]
)
def test_the_caller_sees_a_credential_that_construction_refreshed(
    db_session: Session,
    credential: Credential,
    monkeypatch: pytest.MonkeyPatch,
    probe_error: Exception | None,
) -> None:
    """A perm-sync attempt keeps using its credential after validation, also
    after a failed one, so a token refreshed on the validation's own session
    must reach it."""
    monkeypatch.setattr(factory, "INTEGRATION_TESTS_MODE", False)
    monkeypatch.setattr(registry, "has_named_capability_checks", lambda _: False)
    connector = MagicMock(spec=BaseConnector)
    connector.validate_connector_settings.side_effect = probe_error

    def refresh_on_construction(
        *, db_session: Session, credential: Credential, **_kwargs: object
    ) -> BaseConnector:
        backend_update_credential_json(
            credential, _SOURCE, {"token": "refreshed"}, db_session
        )
        return connector

    monkeypatch.setattr(factory, "instantiate_connector", refresh_on_construction)
    paired = Connector(
        name=f"{_NAME_PREFIX}{uuid4().hex[:8]}",
        source=_SOURCE,
        input_type=InputType.LOAD_STATE,
        connector_specific_config=_CONFIG,
        refresh_freq=None,
        prune_freq=None,
        indexing_start=None,
    )
    db_session.add(paired)
    db_session.commit()

    factory.validate_ccpair_for_user(
        paired.id,
        credential.id,
        AccessType.PUBLIC,
        db_session,
        enforce_creation=False,
        trigger=CapabilityCheckTrigger.PERM_SYNC_ATTEMPT,
        user=None,
    )

    assert credential.credential_json is not None
    assert credential.credential_json.get_value(apply_mask=False) == {
        "token": "refreshed"
    }
