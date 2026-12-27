"""A stream ID comes from the message ID sequence of the session's tenant
schema. A multi-tenant deployment has no chat_message table in public."""

from collections.abc import Generator
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.schema import CreateSchema, DropSchema

from onyx.db.chat import reserve_stream_id
from onyx.db.engine.sql_engine import get_session_with_tenant, get_sqlalchemy_engine

_TENANT_FIRST_ID = 2_000_000_001


@pytest.fixture
def tenant_schema() -> Generator[str, None, None]:
    """A tenant schema with its own chat_message table and ID sequence."""
    tenant = f"stream_tenant_{uuid4().hex[:12]}"
    engine = get_sqlalchemy_engine()
    with engine.begin() as conn:
        conn.execute(CreateSchema(tenant))
        conn.execute(
            text(f'CREATE TABLE "{tenant}".chat_message (id SERIAL PRIMARY KEY)')
        )
        conn.execute(
            text(
                f'ALTER SEQUENCE "{tenant}".chat_message_id_seq '
                f"RESTART WITH {_TENANT_FIRST_ID}"
            )
        )
    try:
        yield tenant
    finally:
        with engine.begin() as conn:
            conn.execute(DropSchema(tenant, cascade=True, if_exists=True))


def test_stream_id_comes_from_the_tenant_sequence(tenant_schema: str) -> None:
    with get_session_with_tenant(tenant_id=tenant_schema) as session:
        assert reserve_stream_id(session) == _TENANT_FIRST_ID
        assert reserve_stream_id(session) == _TENANT_FIRST_ID + 1
