"""Fixtures for skill, plugin and sandbox tests."""

from __future__ import annotations

import hashlib
import io
import zipfile
from collections.abc import Callable, Generator, Iterable, Iterator
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi_users.password import PasswordHelper
from sqlalchemy import delete, text
from sqlalchemy.orm import Session

from onyx.configs.constants import FileOrigin
from onyx.db.engine.sql_engine import (
    SqlEngine,
    get_session_with_current_tenant,
    get_session_with_tenant,
)
from onyx.db.enums import (
    AccountType,
    ModelRole,
)
from onyx.db.llm import (
    fetch_existing_llm_provider,
    fetch_role_model,
    remove_llm_provider,
    set_role_model,
    upsert_llm_provider,
)
from onyx.db.models import (
    Plugin,
    ScheduledTask,
    User,
    UserGroup,
)
from onyx.db.users import delete_user_from_db__no_commit
from onyx.file_store.file_store import get_default_file_store
from onyx.llm.constants import LlmProviderNames
from onyx.server.manage.llm.models import (
    LLMProviderUpsertRequest,
    ModelConfigurationUpsertRequest,
)
from onyx.skills.ingest import delete_bundle_blob
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR
from tests.common.craft.skill_table_isolation import (
    restore_skill_tables,
    snapshot_skill_tables,
)
from tests.common.models import CI_OPENAI_MODEL
from tests.external_dependency_unit.craft.db_helpers import (
    make_skill,
    share_skill_with_group,
)


def _best_effort_delete(model: type[Any], ids: Iterable[Any]) -> None:
    ids = [i for i in ids if i is not None]
    if not ids:
        return
    try:
        token = CURRENT_TENANT_ID_CONTEXTVAR.set(POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE)
        try:
            with get_session_with_current_tenant() as session:
                session.execute(text("SET LOCAL lock_timeout = '10s'"))
                for row_id in ids:
                    row = session.get(model, row_id)
                    if row is not None:
                        session.delete(row)
                session.commit()
        finally:
            CURRENT_TENANT_ID_CONTEXTVAR.reset(token)
    except Exception:
        pass


@pytest.fixture(autouse=True)
def _isolate_skill_tables(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> Generator[None, None, None]:
    """Snapshot the committed skill tables before each test, restore after."""
    snapshot = snapshot_skill_tables(db_session)
    yield
    db_session.rollback()
    restore_skill_tables(db_session, snapshot)


@pytest.fixture(scope="module", autouse=True)
def _seed_default_llm_provider() -> Generator[None, None, None]:
    """Seed a default LLM provider (no-op if one exists); fake key, never invoked."""
    SqlEngine.init_engine(pool_size=10, max_overflow=5)
    token = CURRENT_TENANT_ID_CONTEXTVAR.set(POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE)
    seeded_name: str | None = None
    try:
        with get_session_with_current_tenant() as session:
            if fetch_role_model(session, ModelRole.CHAT) is None:
                seeded_name = f"craft-ci-default-{uuid4().hex[:8]}"
                provider = upsert_llm_provider(
                    LLMProviderUpsertRequest(
                        name=seeded_name,
                        provider=LlmProviderNames.OPENAI,
                        api_key="sk-craft-ci-not-used",
                        api_key_changed=True,
                        model_configurations=[
                            ModelConfigurationUpsertRequest(
                                name=CI_OPENAI_MODEL, is_enabled=True
                            )
                        ],
                    ),
                    db_session=session,
                )
                set_role_model(
                    db_session=session,
                    role=ModelRole.CHAT,
                    provider_id=provider.id,
                    model_name=CI_OPENAI_MODEL,
                )
        yield
    finally:
        if seeded_name is not None:
            with get_session_with_current_tenant() as session:
                existing = fetch_existing_llm_provider(
                    name=seeded_name, db_session=session
                )
                if existing is not None:
                    remove_llm_provider(session, existing.id)
                    session.commit()
        CURRENT_TENANT_ID_CONTEXTVAR.reset(token)


@pytest.fixture(scope="function")
def db_session() -> Generator[Session, None, None]:
    SqlEngine.init_engine(pool_size=10, max_overflow=5)
    with get_session_with_current_tenant() as session:
        yield session


@pytest.fixture(scope="function")
def tenant_context() -> Generator[None, None, None]:
    token = CURRENT_TENANT_ID_CONTEXTVAR.set(POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE)
    try:
        yield
    finally:
        CURRENT_TENANT_ID_CONTEXTVAR.reset(token)


@pytest.fixture(scope="function")
def test_user(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> Generator[User, None, None]:
    """A group-less, permission-less external-permission placeholder.

    That is deliberate: it matches the row production's permission sync creates.
    Use ``make_user(standard_account=True)`` when a test needs real authority.
    """
    password_helper = PasswordHelper()
    user = User(
        id=uuid4(),
        email=f"build_test_{uuid4().hex[:8]}@example.com",
        hashed_password=password_helper.hash(password_helper.generate()),
        is_active=True,
        is_superuser=False,
        is_verified=True,
        account_type=AccountType.EXT_PERM_USER,
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    user_id = user.id
    yield user
    db_session.rollback()
    db_session.execute(delete(ScheduledTask).where(ScheduledTask.user_id == user_id))
    db_session.commit()
    _best_effort_delete(User, [user_id])


def _build_zip(files: dict[str, bytes | str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for path, content in files.items():
            data = content.encode("utf-8") if isinstance(content, str) else content
            zf.writestr(path, data)
    return buf.getvalue()


@pytest.fixture(scope="function")
def seeded_skill(
    db_session: Session,
    request: pytest.FixtureRequest,
    tenant_context: None,  # noqa: ARG001
) -> Callable[..., Plugin]:
    """Factory: create a custom skill's plugin + its bundle in the file store."""
    file_store = get_default_file_store()
    file_store.initialize()
    bundle_file_ids: list[str] = []

    def _cleanup() -> None:
        for file_id in bundle_file_ids:
            try:
                file_store.delete_file(file_id, error_on_missing=False)
            except Exception:
                pass

    request.addfinalizer(_cleanup)

    def _make(
        name: str,
        public: bool = False,
        groups: Iterable[UserGroup] | None = None,
        bundle_files: dict[str, bytes | str] | None = None,
        author_user_id: UUID | None = None,
    ) -> Plugin:
        if bundle_files is None:
            bundle_files = {
                "SKILL.md": (
                    f"---\nname: {name}\ndescription: Seeded skill {name}\n---\n"
                ),
            }
        bundle_bytes = _build_zip(bundle_files)
        bundle_sha256 = hashlib.sha256(bundle_bytes).hexdigest()

        bundle_file_id = file_store.save_file(
            content=io.BytesIO(bundle_bytes),
            display_name=f"{name}.zip",
            file_origin=FileOrigin.SKILL_BUNDLE,
            file_type="application/zip",
        )
        bundle_file_ids.append(bundle_file_id)

        skill = make_skill(
            db_session,
            name=name,
            is_public=public,
            author_user_id=author_user_id,
            description=f"Seeded skill {name}",
            bundle_file_id=bundle_file_id,
            bundle_sha256=bundle_sha256,
        )
        db_session.commit()
        db_session.refresh(skill)

        for group in groups or []:
            share_skill_with_group(db_session, skill, group)
        db_session.commit()
        return skill

    return _make


@pytest.fixture
def bundle_ids() -> Iterator[list[str]]:
    ids: list[str] = []
    yield ids
    file_store = get_default_file_store()
    for bundle_file_id in ids:
        delete_bundle_blob(file_store, bundle_file_id)


@pytest.fixture(scope="module")
def created_user_ids() -> Iterator[list[UUID]]:
    """Users the module made. They go after the last test, once the skill
    table restore has removed the plugins that their marketplaces hold."""
    ids: list[UUID] = []
    yield ids
    with get_session_with_tenant(
        tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
    ) as session:
        for user_id in ids:
            user = session.get(User, user_id)
            if user is not None:
                delete_user_from_db__no_commit(user, session)
        session.commit()
