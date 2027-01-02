import uuid
from types import TracebackType
from typing import Any

from onyx.cache.factory import get_cache_backend
from onyx.cache.interface import CacheLock
from onyx.configs.constants import DocumentSource
from onyx.connectors.credential_families import (
    to_source_credential_json,
    to_stored_credential_json,
)
from onyx.connectors.interfaces import CredentialsProviderInterface
from onyx.db.credentials import fetch_credential_or_raise
from onyx.db.engine.sql_engine import get_session_with_tenant
from onyx.utils.credential_audit import emit_credential_access
from shared_configs.contextvars import get_current_tenant_id


class OnyxDBCredentialsProvider(
    CredentialsProviderInterface["OnyxDBCredentialsProvider"]
):
    """Implementation to allow the connector to callback and update credentials in the db.
    Required in cases where credentials can rotate while the connector is running.
    """

    # A killed process leaves the lock behind for this long. It must outlast a
    # token renewal, and end within the 10 minutes in which Atlassian still
    # accepts a spent refresh token, so that the next process can recover.
    LOCK_TTL_SECONDS = 300
    # Workers of older versions take the lock for 900 seconds.
    LOCK_WAIT_SECONDS = 900

    def __init__(self, tenant_id: str, source: DocumentSource, credential_id: int):
        """``source`` is the source of the connector using the credential. It
        picks the keys the connector reads and writes, which for a family
        credential may not be the credential's own source."""
        self._tenant_id = tenant_id
        self._source = source
        self._credential_id = credential_id

        # Keyed by credential only: connectors of different sources can share a
        # family credential, and their renewals must not overlap either.
        self.lock_key = f"da_lock:credential_{credential_id}"
        self._lock: CacheLock = get_cache_backend(tenant_id=tenant_id).lock(
            self.lock_key, timeout=self.LOCK_TTL_SECONDS
        )

    def __enter__(self) -> "OnyxDBCredentialsProvider":
        acquired = self._lock.acquire(blocking_timeout=self.LOCK_WAIT_SECONDS)
        if not acquired:
            raise RuntimeError(f"Could not acquire lock for key: {self.lock_key}")

        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Release the lock when exiting the context."""
        if self._lock and self._lock.owned():
            self._lock.release()

    def get_tenant_id(self) -> str | None:
        return self._tenant_id

    def get_provider_key(self) -> str:
        return str(self._credential_id)

    def get_credentials(self) -> dict[str, Any]:
        with get_session_with_tenant(tenant_id=self._tenant_id) as db_session:
            credential = fetch_credential_or_raise(db_session, self._credential_id)

            if credential is None:
                raise ValueError(
                    f"No credential found: credential={self._credential_id}"
                )

            if credential.credential_json is None:
                return {}

            # Audit the connector credential decrypt (best-effort, never raises).
            emit_credential_access(
                credential_type="connector",
                provider=str(self._source),
                row_id=self._credential_id,
            )
            return to_source_credential_json(
                self._source, credential.credential_json.get_value(apply_mask=False)
            )

    def set_credentials(self, credential_json: dict[str, Any]) -> None:
        with get_session_with_tenant(tenant_id=self._tenant_id) as db_session:
            try:
                credential = fetch_credential_or_raise(
                    db_session, self._credential_id, for_update=True
                )

                if credential is None:
                    raise ValueError(
                        f"No credential found: credential={self._credential_id}"
                    )

                current_stored_json = (
                    credential.credential_json.get_value(apply_mask=False)
                    if credential.credential_json
                    else {}
                )
                credential.credential_json = (  # ty: ignore[invalid-assignment]
                    to_stored_credential_json(
                        self._source, credential_json, current_stored_json
                    )
                )
                db_session.commit()
            except Exception:
                db_session.rollback()
                raise

    def is_dynamic(self) -> bool:
        return True


def build_db_credentials_provider(
    source: DocumentSource, credential_id: int
) -> OnyxDBCredentialsProvider:
    """Builds the DB-backed provider for a persisted credential.

    ``instantiate_connector`` and source-operation gateways route through this
    one site so the decrypt-audit, refresh write-back, and rotation-lock
    guarantees stay uniform.
    """
    return OnyxDBCredentialsProvider(get_current_tenant_id(), source, credential_id)


class OnyxStaticCredentialsProvider(
    CredentialsProviderInterface["OnyxStaticCredentialsProvider"]
):
    """Implementation (a very simple one!) to handle static credentials."""

    def __init__(
        self,
        tenant_id: str | None,
        connector_name: str,
        credential_json: dict[str, Any],
    ):
        self._tenant_id = tenant_id
        self._connector_name = connector_name
        self._credential_json = credential_json

        self._provider_key = str(uuid.uuid4())

    def __enter__(self) -> "OnyxStaticCredentialsProvider":
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        pass

    def get_tenant_id(self) -> str | None:
        return self._tenant_id

    def get_provider_key(self) -> str:
        return self._provider_key

    def get_credentials(self) -> dict[str, Any]:
        return self._credential_json

    def set_credentials(self, credential_json: dict[str, Any]) -> None:
        self._credential_json = credential_json

    def is_dynamic(self) -> bool:
        return False
