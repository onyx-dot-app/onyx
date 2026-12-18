from datetime import datetime, timezone
from typing import Literal

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from onyx.db.engine.sql_engine import get_session_for_schema_on_shard
from onyx.db.engine.tenant_utils import schema_exists_on_connection
from onyx.db.models import ApiKey, ScimToken
from onyx.db.pat import active_pat_query

WorkspaceCredential = tuple[Literal["pat", "api_key", "scim"], str]


def _matches_credential(db: Session, credential: WorkspaceCredential) -> bool:
    # Route dependencies still own identity, permissions and usage tracking.
    kind, digest = credential
    if kind == "pat":
        query = active_pat_query(digest, datetime.now(timezone.utc))
    elif kind == "api_key":
        query = (
            select(ApiKey.id)
            .join(ApiKey.user)
            .filter_by(is_active=True)
            .where(ApiKey.hashed_api_key == digest)
        )
    elif kind == "scim":
        query = select(ScimToken.id).where(
            ScimToken.hashed_token == digest, ScimToken.is_active
        )
    else:
        return False
    return bool(db.scalar(select(query.exists())))


def check_workspace(
    shard: str, tenant_id: str, credential: WorkspaceCredential | None
) -> bool:
    with get_session_for_schema_on_shard(shard_name=shard, schema_name=tenant_id) as db:
        db.execute(text("SET LOCAL statement_timeout = '2s'"))
        if not schema_exists_on_connection(db.connection(), tenant_id):
            return False
        return credential is None or _matches_credential(db, credential)
