from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import delete
from sqlalchemy.orm import Session

from onyx.configs.constants import DocumentSource
from onyx.connectors.models import InputType
from onyx.db.enums import AccessType, ConnectorCredentialPairStatus
from onyx.db.models import (
    Connector,
    ConnectorCredentialPair,
    Credential,
    ExternalGroupPermissionSyncAttempt,
)
from onyx.db.permission_sync_attempt import (
    create_external_group_sync_attempt,
    mark_external_group_sync_attempt_in_progress,
)
from tests.external_dependency_unit.conftest import create_test_user


def create_test_connector_credential_pair(
    db_session: Session,
    source: DocumentSource = DocumentSource.GOOGLE_DRIVE,
    access_type: AccessType = AccessType.PUBLIC,
) -> ConnectorCredentialPair:
    """Create a test connector credential pair for testing.

    Names carry a random suffix so repeated runs against the same scratch
    database do not collide.
    """
    suffix = uuid4().hex[:8]
    user = create_test_user(db_session, f"perm_sync_{suffix}")

    connector = Connector(
        name=f"Test {source.value} Connector {suffix}",
        source=source,
        input_type=InputType.LOAD_STATE,
        connector_specific_config={},
        refresh_freq=None,
        prune_freq=None,
        indexing_start=datetime.now(timezone.utc),
    )
    db_session.add(connector)
    db_session.flush()

    credential = Credential(
        credential_json={},
        user_id=user.id,
        admin_public=True,
    )
    db_session.add(credential)
    db_session.flush()
    # Expire the credential so it reloads from DB with SensitiveValue wrapper
    db_session.expire(credential)

    cc_pair = ConnectorCredentialPair(
        connector_id=connector.id,
        credential_id=credential.id,
        name=f"Test CC Pair {suffix}",
        status=ConnectorCredentialPairStatus.ACTIVE,
        access_type=access_type,
    )
    db_session.add(cc_pair)
    db_session.commit()

    return cc_pair


@contextmanager
def running_group_sync_attempt(db_session: Session, cc_pair_id: int) -> Iterator[int]:
    """An IN_PROGRESS group sync attempt for direct calls to the group sync
    writes. Deleted on exit, so the cc-pair can be deleted and can get a new
    attempt."""
    attempt_id = create_external_group_sync_attempt(cc_pair_id, db_session)
    mark_external_group_sync_attempt_in_progress(attempt_id, db_session)
    try:
        yield attempt_id
    finally:
        db_session.rollback()
        db_session.execute(
            delete(ExternalGroupPermissionSyncAttempt).where(
                ExternalGroupPermissionSyncAttempt.id == attempt_id
            )
        )
        db_session.commit()
