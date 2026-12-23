import hashlib
import logging
import math
import re
import time
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from typing import Protocol
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from fastapi_users.password import PasswordHelper
from sqlalchemy import create_engine, delete, event, or_, select, text, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from onyx.configs import app_configs
from onyx.db.chat import delete_chat_artifact_files
from onyx.db.connector import create_initial_default_connector
from onyx.db.connector_credential_pair import associate_default_cc_pair
from onyx.db.credentials import create_initial_public_credential
from onyx.db.engine.async_sql_engine import abandon_async_engines
from onyx.db.engine.sql_engine import SqlEngine, get_session_with_current_tenant
from onyx.db.enums import AccountType, ModelRole, UserFileStatus
from onyx.db.llm import (
    fetch_existing_llm_provider,
    fetch_role_model,
    remove_llm_provider,
    set_role_model,
    upsert_llm_provider,
)
from onyx.db.models import (
    ChatArtifact,
    ChatArtifactVersion,
    ChatSession,
    Integration,
    LibraryFolder,
    MCPServer,
    MCPServer__UserGroup,
    Persona,
    Persona__DocumentSet,
    Persona__PersonaLabel,
    Persona__User,
    Persona__UserGroup,
    Project__UserFile,
    Tool,
    User,
    User__UserGroup,
    UserFile,
    UserProject,
)
from onyx.db.search_settings import get_current_search_settings
from onyx.db.usage import (
    UsageType,
    current_calendar_period,
    delete_usage,
    get_usage,
    increment_usage,
)
from onyx.db.users import assign_user_to_default_groups__no_commit
from onyx.document_index.opensearch import pre_swap_warmup
from onyx.file_store.file_store import get_default_file_store
from onyx.llm.constants import LlmProviderNames
from onyx.natural_language_processing.search_nlp_models import EmbeddingModel
from onyx.server.manage.llm.models import (
    LLMProviderUpsertRequest,
    ModelConfigurationUpsertRequest,
)
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR
from shared_configs.model_server_models import EmbedRequest, EmbedResponse
from tests.common.models import CI_OPENAI_MODEL
from tests.external_dependency_unit.full_setup import ensure_full_deployment_setup
from tests.external_dependency_unit.session_state_guard import (
    reset_leaked_session_settings,
)
from tests.utils.pytest_secrets import (
    pytest_collection_modifyitems as pytest_collection_modifyitems,
)
from tests.utils.pytest_secrets import pytest_configure as pytest_configure
from tests.utils.pytest_secrets import test_secrets as test_secrets


@pytest.fixture
def audit_stream(
    caplog: pytest.LogCaptureFixture,
    enterprise_audit: None,  # noqa: ARG001
) -> Generator[None, None, None]:
    """``onyx.audit`` sets ``propagate=False``, so caplog's root handler never sees
    its records; hang caplog's handler below that barrier instead. Not autouse — it
    would feed audit records to tests that capture logs for other reasons. Enables
    EE and the Enterprise tier, which audit emission needs.
    """
    audit_logger = logging.getLogger("onyx.audit")
    audit_logger.addHandler(caplog.handler)
    try:
        yield
    finally:
        audit_logger.removeHandler(caplog.handler)


@pytest.fixture(autouse=True)
def no_leaked_db_session_settings() -> Generator[None, None, None]:
    """Fail the test that returns a pooled connection with session settings on
    it, instead of a later test that happens to check that connection out."""
    yield
    leaks = reset_leaked_session_settings()
    if leaks:
        pytest.fail(
            "This test left Postgres session settings on pooled connections: "
            f"{leaks}. Use SET LOCAL, reset the setting, or run on the "
            "`isolated_engine` fixture."
        )


@pytest.fixture(autouse=True)
def library_enabled() -> Generator[None, None, None]:
    """Turns the Library on (LIBRARY_ENABLED, off by default), which the
    Library tests need. A test of a deployment without it patches it off."""
    with patch.object(app_configs, "LIBRARY_ENABLED", True):
        yield


@pytest.fixture(autouse=True)
def no_pre_swap_warmup() -> Generator[None, None, None]:
    """Turns off the pre-swap warm-up, so swap gate tests do not wait on a warm-up
    task that no worker runs. Warm-up tests turn it on with their own patch."""
    with patch.object(pre_swap_warmup, "PRE_SWAP_WARMUP_MAX_QUERIES", 0):
        yield


_POOL_SIZE = 10
_MAX_OVERFLOW = 5


@pytest.fixture(scope="session", autouse=True)
def suite_engine() -> None:
    """Create the engine before any directory does. Tests from different
    directories share one session, and the first init_engine call sets the pool
    size. Some directories ask for a pool that is too small for the concurrency
    tests of others."""
    SqlEngine.init_engine(pool_size=_POOL_SIZE, max_overflow=_MAX_OVERFLOW)


@pytest.fixture(autouse=True)
def engines_from_earlier_tests() -> Generator[None, None, None]:
    """Keep engine state of one test out of the next. A test that resets the
    engine leaves none. An async engine keeps connections that belong to the
    event loop of the test that made it."""
    SqlEngine.init_engine(pool_size=_POOL_SIZE, max_overflow=_MAX_OVERFLOW)
    yield
    abandon_async_engines()


@pytest.fixture(scope="session")
def default_cc_pair() -> None:
    """Seed the default pair as app startup does. It takes id 1, which the
    connector routes hide. On a new database without it, the first pair a test
    creates gets that id."""
    SqlEngine.init_engine(pool_size=_POOL_SIZE, max_overflow=_MAX_OVERFLOW)
    with get_session_with_current_tenant() as session:
        create_initial_public_credential(session)
        create_initial_default_connector(session)
        associate_default_cc_pair(session)


@pytest.fixture(scope="function")
def db_session(
    default_cc_pair: None,  # noqa: ARG001
) -> Generator[Session, None, None]:
    """Create a database session for testing using the actual PostgreSQL database"""
    with get_session_with_current_tenant() as session:
        yield session


class SandboxSecondsDelta(Protocol):
    def __call__(self) -> float: ...


@pytest.fixture
def sandbox_seconds_delta(
    db_session: Session,
) -> Generator[SandboxSecondsDelta, None, None]:
    """The tenant's sandbox seconds added during the test, in the current
    calendar period. Restores the amount from before the test afterwards."""
    period = current_calendar_period()
    before = get_usage(db_session, UsageType.SANDBOX_SECONDS, period)

    def delta() -> float:
        db_session.expire_all()
        return get_usage(db_session, UsageType.SANDBOX_SECONDS, period) - before

    yield delta
    with get_session_with_current_tenant() as session:
        delete_usage(session, UsageType.SANDBOX_SECONDS, period)
        if before:
            increment_usage(session, UsageType.SANDBOX_SECONDS, before, period)
        session.commit()


@pytest.fixture
def executed_sql(db_session: Session) -> Generator[list[str], None, None]:
    """Every SQL statement run on the test engine while the fixture is active."""
    statements: list[str] = []

    def capture_statement(statement: str, **_event: object) -> None:
        statements.append(statement)

    engine = db_session.get_bind()
    event.listen(engine, "before_cursor_execute", capture_statement, named=True)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", capture_statement)


@pytest.fixture(scope="session", autouse=True)
def direct_tools_for_scripted_chats() -> Generator[None, None, None]:
    """Most scripted chats emit direct tool calls. Mode-specific tests override this."""
    with patch("onyx.chat.agent.CODE_MODE_ENABLED", False):
        yield


@pytest.fixture(scope="session", autouse=True)
def litellm_imported() -> None:
    """A deployment imports LiteLLM at its first model call. A scripted chat
    makes none, so the first background turn that reads a prompt cache
    setting imports it: thousands of modules, which take more than 30 seconds
    on a loaded machine, inside a test's wait for that turn."""
    import onyx.llm.litellm_singleton  # noqa: F401


@pytest.fixture(params=[False, True], ids=["direct", "code_mode"])
def code_mode(request: pytest.FixtureRequest) -> Generator[bool, None, None]:
    """Run the test with CODE_MODE_ENABLED off and on, for chat flows whose
    behavior depends on it."""
    with patch("onyx.chat.agent.CODE_MODE_ENABLED", request.param):
        yield request.param


@pytest.fixture
def isolated_engine(
    db_session: Session,  # noqa: ARG001 - initializes SqlEngine
) -> Generator[Engine, None, None]:
    """An engine with no pool, for tests that change session state (search_path,
    lock_timeout) or hand a connection to migration code. Each connection closes
    when the test returns it, so none of that state reaches the shared app pool."""
    engine = create_engine(SqlEngine.get_engine().url, poolclass=NullPool)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture(scope="session")
def full_deployment_setup() -> Generator[None, None, None]:
    """Optional fixture to perform full deployment-like setup on demand.

    Import and call tests.external_dependency_unit.full_setup.ensure_full_deployment_setup
    to initialize Postgres defaults and the document index.
    """
    ensure_full_deployment_setup()
    yield


@pytest.fixture(scope="function")
def tenant_context() -> Generator[None, None, None]:
    """Set up tenant context for testing"""
    token = CURRENT_TENANT_ID_CONTEXTVAR.set(POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE)
    try:
        yield
    finally:
        # Reset the tenant context after the test
        CURRENT_TENANT_ID_CONTEXTVAR.reset(token)


def create_test_user(
    db_session: Session,
    email_prefix: str,
    account_type: AccountType = AccountType.STANDARD,
    is_admin: bool = False,
    assign_default_group: bool = True,
) -> User:
    """Create a test user. Assigns the seeded Basic
    (or Admin if is_admin=True) default group and populates
    effective_permissions; skipped for BOT/EXT_PERM_USER/ANONYMOUS.

    Pass assign_default_group=False for the group-less case — a service account
    in no group is what the old LIMITED role described."""
    unique_email = f"{email_prefix}_{uuid4().hex[:8]}@example.com"

    password_helper = PasswordHelper()
    password = password_helper.generate()
    hashed_password = password_helper.hash(password)

    user = User(
        id=uuid4(),
        email=unique_email,
        hashed_password=hashed_password,
        is_active=True,
        is_superuser=False,
        is_verified=True,
        account_type=account_type,
    )
    db_session.add(user)
    db_session.flush()

    if assign_default_group:
        assign_user_to_default_groups__no_commit(db_session, user, is_admin=is_admin)

    db_session.commit()
    db_session.refresh(user)
    return user


def wait_for_lock_waiter(
    observer: Session, holder_pid: int | None = None, timeout: float = 10.0
) -> int:
    """Return the PID of a backend waiting on the holder (defaulting to the observer)."""
    deadline = time.monotonic() + timeout
    while True:
        waiter = observer.scalar(
            text(
                "SELECT pid FROM pg_locks WHERE NOT granted "
                "AND COALESCE(:holder, pg_backend_pid()) = ANY(pg_blocking_pids(pid))"
            ),
            {"holder": holder_pid},
        )
        if waiter is not None:
            return int(waiter)
        assert time.monotonic() < deadline, "no session waited on the held lock"
        time.sleep(0.05)  # test-flakes: allow Postgres has no lock-wait notification


def create_processing_user_file(db_session: Session, user_id: UUID) -> UserFile:
    """Insert a UserFile in PROCESSING status and return it."""
    uf = UserFile(
        id=uuid4(),
        user_id=user_id,
        file_id=f"test_file_{uuid4().hex[:8]}",
        name=f"test_{uuid4().hex[:8]}.txt",
        file_type="text/plain",
        status=UserFileStatus.PROCESSING,
    )
    db_session.add(uf)
    db_session.commit()
    db_session.refresh(uf)
    return uf


def delete_test_user(db_session: Session, *users: User) -> None:
    """Tear down users created by create_test_user. Clears default-group
    membership first — user__user_group.user_id has no ON DELETE CASCADE, so a
    bare delete(user) raises ForeignKeyViolation. Mirrors the production delete
    path in onyx.db.users."""
    _delete_users(db_session, [user.id for user in users])


def _delete_users(db_session: Session, user_ids: Sequence[UUID]) -> None:
    db_session.execute(
        delete(User__UserGroup).where(User__UserGroup.user_id.in_(user_ids))
    )
    db_session.execute(delete(User).where(User.__table__.c.id.in_(user_ids)))


class MakeTestUser(Protocol):
    def __call__(
        self,
        email_prefix: str,
        account_type: AccountType = AccountType.STANDARD,
        is_admin: bool = False,
        assign_default_group: bool = True,
    ) -> User: ...


def delete_test_users_and_owned_rows(
    db_session: Session, user_ids: Sequence[UUID], emails: Sequence[str]
) -> None:
    """Delete test-owned chat resources and their non-cascading links."""
    db_session.rollback()
    # Published files, thumbnails and previews are file records, which a
    # chat's delete leaves; a user without any never reaches the file store.
    artifact_files = db_session.scalars(
        select(ChatArtifactVersion.file_id)
        .join(ChatArtifact, ChatArtifact.id == ChatArtifactVersion.artifact_id)
        .where(ChatArtifact.user_id.in_(user_ids))
    ).all()
    if artifact_files:
        delete_chat_artifact_files(artifact_files)
    # A chat's or user's delete only sets the row's chat and user NULL.
    db_session.execute(delete(ChatArtifact).where(ChatArtifact.user_id.in_(user_ids)))
    # owner_user_id is NO ACTION, so the user delete needs the folders gone.
    db_session.execute(
        delete(LibraryFolder).where(LibraryFolder.owner_user_id.in_(user_ids))
    )
    persona_ids = select(Persona.id).where(Persona.user_id.in_(user_ids))
    persona_id_list = list(db_session.scalars(persona_ids))
    db_session.execute(delete(ChatSession).where(ChatSession.user_id.in_(user_ids)))
    db_session.execute(
        update(ChatSession)
        .where(ChatSession.persona_id.in_(persona_id_list))
        .values(persona_id=None)
    )
    db_session.execute(
        delete(Persona__User).where(
            or_(
                Persona__User.user_id.in_(user_ids),
                Persona__User.persona_id.in_(persona_id_list),
            )
        )
    )
    for association in (
        Persona__DocumentSet,
        Persona__UserGroup,
        Persona__PersonaLabel,
    ):
        db_session.execute(
            delete(association).where(association.persona_id.in_(persona_id_list))
        )
    db_session.execute(delete(Persona).where(Persona.id.in_(persona_id_list)))
    server_ids = select(MCPServer.id).where(MCPServer.owner.in_(emails))
    db_session.execute(
        delete(MCPServer__UserGroup).where(
            MCPServer__UserGroup.mcp_server_id.in_(server_ids)
        )
    )
    server_integration_ids = list(
        db_session.scalars(
            select(MCPServer.integration_id).where(MCPServer.owner.in_(emails))
        )
    )
    db_session.execute(delete(MCPServer).where(MCPServer.owner.in_(emails)))
    db_session.execute(
        delete(Integration).where(Integration.id.in_(server_integration_ids))
    )
    db_session.execute(delete(Tool).where(Tool.user_id.in_(user_ids)))
    project_ids = select(UserProject.id).where(UserProject.user_id.in_(user_ids))
    file_ids = select(UserFile.id).where(UserFile.user_id.in_(user_ids))
    db_session.execute(
        update(ChatSession)
        .where(ChatSession.project_id.in_(project_ids))
        .values(project_id=None)
    )
    db_session.execute(
        delete(Project__UserFile).where(
            or_(
                Project__UserFile.project_id.in_(project_ids),
                Project__UserFile.user_file_id.in_(file_ids),
            )
        )
    )
    db_session.execute(delete(UserFile).where(UserFile.user_id.in_(user_ids)))
    db_session.execute(delete(UserProject).where(UserProject.user_id.in_(user_ids)))
    _delete_users(db_session, user_ids)
    db_session.commit()


@pytest.fixture
def make_test_user(db_session: Session) -> Generator[MakeTestUser, None, None]:
    """Create users with `create_test_user`; teardown deletes them and the rows
    they own."""
    created: list[tuple[UUID, str]] = []

    def make(
        email_prefix: str,
        account_type: AccountType = AccountType.STANDARD,
        is_admin: bool = False,
        assign_default_group: bool = True,
    ) -> User:
        user = create_test_user(
            db_session, email_prefix, account_type, is_admin, assign_default_group
        )
        created.append((user.id, user.email))
        return user

    try:
        yield make
    finally:
        if created:
            delete_test_users_and_owned_rows(
                db_session,
                [user_id for user_id, _ in created],
                [email for _, email in created],
            )


def ensure_default_llm_provider(
    db_session: Session, provider_name: str, api_key: str
) -> None:
    """Make the test provider's model the default chat model."""
    provider = upsert_llm_provider(
        llm_provider_upsert_request=LLMProviderUpsertRequest(
            name=provider_name,
            provider=LlmProviderNames.OPENAI,
            api_key=api_key,
            is_public=True,
            model_configurations=[
                ModelConfigurationUpsertRequest(
                    name=CI_OPENAI_MODEL,
                    is_enabled=True,
                )
            ],
            groups=[],
        ),
        db_session=db_session,
    )
    set_role_model(db_session, ModelRole.CHAT, provider.id, CI_OPENAI_MODEL)


@contextmanager
def temporary_default_llm_provider(
    db_session: Session, api_key: str
) -> Generator[None, None, None]:
    """Use a private test provider and restore the previous chat default."""
    previous = fetch_role_model(db_session, ModelRole.CHAT)
    previous_default = (
        None if previous is None else (previous.llm_provider_id, previous.name)
    )
    provider_name = f"test-provider-{uuid4().hex}"
    try:
        ensure_default_llm_provider(db_session, provider_name, api_key)
        yield
    finally:
        db_session.rollback()
        if previous_default is not None:
            set_role_model(db_session, ModelRole.CHAT, *previous_default)
        # Removing the temporary provider also empties the roles its models held.
        provider = fetch_existing_llm_provider(provider_name, db_session)
        if provider is not None:
            remove_llm_provider(db_session, provider.id)


@pytest.fixture
def default_llm_provider(db_session: Session) -> Generator[None, None, None]:
    """A default provider for tests that mock the LLM, so its key is never used."""
    with temporary_default_llm_provider(db_session, "test"):
        yield


@pytest.fixture(scope="module")
def initialize_file_store() -> Generator[None, None, None]:
    """Initialize the file store for testing.

    Scoped to module level since file store initialization is idempotent
    and doesn't need to be reset between tests.
    """
    get_default_file_store().initialize()
    yield


def _word_vector(text: str, dim: int) -> list[float]:
    """A unit vector of the text's hashed words: texts that share words are
    close, so semantic search ranks the texts that hold the query's words."""
    vector = [0.0] * dim
    vector[0] = 1e-3  # never the zero vector, which cosine similarity rejects
    for word in re.findall(r"\w+", text.lower()):
        bucket = int.from_bytes(hashlib.blake2b(word.encode()).digest()[:8], "big")
        vector[bucket % dim] += 1.0
    norm = math.sqrt(sum(value * value for value in vector))
    return [value / norm for value in vector]


@pytest.fixture
def fake_embeddings(db_session: Session) -> Generator[None, None, None]:
    """Embed indexing passages and search queries in-process, without the
    model server, at the current search settings' dimension."""
    dim = get_current_search_settings(db_session).final_embedding_dim

    def _embed(
        self: EmbeddingModel,  # noqa: ARG001
        embed_request: EmbedRequest,
        *args: object,  # noqa: ARG001
        **kwargs: object,  # noqa: ARG001
    ) -> EmbedResponse:
        return EmbedResponse(
            embeddings=[_word_vector(text, dim) for text in embed_request.texts]
        )

    with patch.object(EmbeddingModel, "_make_model_server_request", _embed):
        yield
