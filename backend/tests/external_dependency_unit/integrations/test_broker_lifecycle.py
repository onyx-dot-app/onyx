from unittest.mock import call, patch

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from onyx.db.integration_connection import delete_connection__no_commit
from onyx.db.models import IntegrationBrokerGrant
from onyx.integrations import broker_client, broker_lifecycle
from onyx.integrations.connection_models import ConnectionSecret
from tests.external_dependency_unit.integration_helpers import (
    delete_integrations,
    make_mcp_integration,
)
from tests.external_dependency_unit.integrations.conftest import add_connection


@pytest.mark.parametrize("cascade", [True, False])
def test_recovery_and_release(db_session: Session, cascade: bool) -> None:
    integration, _ = make_mcp_integration(db_session)
    with (
        patch.object(broker_lifecycle, "CLIENT") as client,
        patch.object(
            broker_client,
            "activate",
            side_effect=[broker_client.BrokerUnavailable, None, None],
        ) as activate,
        patch.object(
            broker_client,
            "release",
            side_effect=[broker_client.BrokerUnavailable, None, None],
        ) as release,
    ):
        first = add_connection(
            db_session, integration, None, ConnectionSecret(broker_grant_id="first")
        )
        broker_lifecycle.confirm(first.id)
        broker_lifecycle.reconcile()
        assert activate.call_args_list == [call(client, "first")]
        db_session.execute(update(IntegrationBrokerGrant).values(retry_at=func.now()))
        db_session.commit()
        broker_lifecycle.reconcile()
        second = add_connection(
            db_session, integration, None, ConnectionSecret(broker_grant_id="second")
        )
        assert first.id == second.id
        broker_lifecycle.reconcile()
        assert activate.call_args_list == [
            call(client, "first"),
            call(client, "first"),
            call(client, "second"),
        ]
        assert release.call_args_list == [call(client, "first")]
        db_session.execute(update(IntegrationBrokerGrant).values(retry_at=func.now()))
        db_session.commit()
        broker_lifecycle.reconcile()
        if cascade:
            delete_integrations(db_session, [integration.id])
        else:
            delete_connection__no_commit(db_session, integration.id, None)
            db_session.commit()
        broker_lifecycle.reconcile()
        assert release.call_args_list == [
            call(client, "first"),
            call(client, "first"),
            call(client, "second"),
        ]
        assert db_session.scalar(select(IntegrationBrokerGrant)) is None


@pytest.mark.parametrize("replaced", [True, False])
def test_rejected_activation(db_session: Session, replaced: bool) -> None:
    integration, _ = make_mcp_integration(db_session)
    first = add_connection(
        db_session, integration, None, ConnectionSecret(broker_grant_id="expired")
    )

    def reject(*_args: object) -> None:
        if replaced:
            add_connection(
                db_session,
                integration,
                None,
                ConnectionSecret(access_token="replacement"),
            )
        raise broker_client.BrokerRejected

    with (
        patch.object(broker_lifecycle, "CLIENT") as client,
        patch.object(broker_client, "activate", side_effect=reject) as activate,
        patch.object(broker_client, "release") as release,
    ):
        broker_lifecycle.confirm(first.id)
        broker_lifecycle.reconcile()
        db_session.refresh(first)
        assert first.status.value == ("connected" if replaced else "needs_reconnect")
        activate.assert_called_once_with(client, "expired")
        release.assert_called_once_with(client, "expired")
