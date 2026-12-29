import ast
import os
import socket
import subprocess
import threading
from collections.abc import Callable, Generator, Iterator
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
import uvicorn

# Enables test-only server behavior, e.g. ToolCallDebug packets.
os.environ["INTEGRATION_TESTS_MODE"] = "true"

# Backend directory (`/workspace/backend`) — root for alembic / craft / etc.
BACKEND_DIR = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)


def load_env_vars(env_file: str = ".env") -> None:
    current_dir = os.path.dirname(os.path.abspath(__file__))
    env_path = os.path.join(current_dir, env_file)
    try:
        with open(env_path, "r") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#"):
                    key, value = line.split("=", 1)
                    # Preserve explicitly pre-set vars (e.g. INTEGRATION_TESTS_MODE).
                    os.environ.setdefault(key, value.strip())
        print("Successfully loaded environment variables")
    except FileNotFoundError:
        print(f"File {env_file} not found")


# Env must be in place before any onyx.* / shared_configs imports below pull
# in module-level constants that read os.environ once.
load_env_vars()

# Configure mail before the API imports its settings. Keep all Cloud test
# messages in the test process, even when a developer has real mail credentials.
if os.environ.get("MULTI_TENANT", "").lower() == "true":
    os.environ.setdefault("USER_AUTH_SECRET", uuid4().hex)
    with socket.socket() as smtp_socket:
        smtp_socket.bind(("127.0.0.1", 0))
        os.environ.update(
            SMTP_SERVER="127.0.0.1",
            SMTP_PORT=str(smtp_socket.getsockname()[1]),
            SMTP_STARTTLS="false",
            EMAIL_FROM="onyx@example.com",
            SMTP_USER="",
            SMTP_PASS="",
            SENDGRID_API_KEY="",
            EMAIL_PROVIDER="",
        )

from fastapi.testclient import TestClient  # noqa: E402

# Import `onyx.main` BEFORE calling fetch_versioned_implementation ourselves.
# onyx.main's module body (line 706) already calls fetch_versioned_implementation
# under set_is_ee_if_available(). If our fixture is the first to invoke
# the dispatcher, the recursion goes:
#   fixture -> fetch_versioned_implementation -> import ee.onyx.main
#     -> ee.onyx.main line 53 `from onyx.main import get_application`
#     -> onyx.main line 706 calls fetch_versioned_implementation again
#     -> tries to import ee.onyx.main (mid-init), AttributeError on get_application.
# Letting onyx.main load first means ee.onyx.main's back-reference to
# onyx.main.get_application (defined at line 429, before line 706) resolves cleanly.
import onyx.main  # noqa: E402, F401
from onyx.background.celery.apps.client import celery_app  # noqa: E402
from onyx.configs.app_configs import DISABLE_VECTOR_DB  # noqa: E402
from onyx.configs.constants import CELERY_WORKER_QUEUES, DocumentSource  # noqa: E402
from onyx.db.engine.sql_engine import (  # noqa: E402
    SqlEngine,
    get_session_with_current_tenant,
)
from onyx.llm.model_capabilities import ToolFamily  # noqa: E402
from onyx.utils.variable_functionality import (  # noqa: E402
    fetch_versioned_implementation,
)
from shared_configs.configs import MULTI_TENANT  # noqa: E402
from tests.integration.common_utils import http_client  # noqa: E402
from tests.integration.common_utils.constants import (  # noqa: E402
    ADMIN_USER_NAME,
    API_SERVER_URL,
    GENERAL_HEADERS,
)
from tests.integration.common_utils.document_index import (  # noqa: E402
    DocumentIndexClient,
)
from tests.integration.common_utils.managers.api_key import APIKeyManager  # noqa: E402
from tests.integration.common_utils.managers.document import (  # noqa: E402
    DocumentManager,
)
from tests.integration.common_utils.managers.image_generation import (  # noqa: E402
    ImageModelManager,
)
from tests.integration.common_utils.managers.llm_provider import (  # noqa: E402
    LLMProviderManager,
)
from tests.integration.common_utils.managers.mock_llm import (  # noqa: E402
    CLAUDE_MOCK_LLM_MODEL_NAME,
    MockLLMScript,
    set_mock_llm_api_base,
)
from tests.integration.common_utils.managers.user import (  # noqa: E402
    DEFAULT_PASSWORD,
    UserManager,
    build_email,
)
from tests.integration.common_utils.managers.user_group import (  # noqa: E402
    UserGroupManager,
)
from tests.integration.common_utils.reset import (  # noqa: E402
    _seed_dev_license_if_set,
    alembic_config,
    celery_worker_name,
    reset_all,
    reset_all_multitenant,
    restore_postgres_from_template,
)
from tests.integration.common_utils.test_models import (  # noqa: E402
    DATestAPIKey,
    DATestImageModel,
    DATestLLMProvider,
    DATestUser,
    SimpleTestDocument,
)
from tests.integration.mock_services.mock_llm_server.server import (  # noqa: E402
    run_in_thread,
)

BASIC_USER_NAME = "basic_user"

DocumentBuilderType = Callable[[list[str]], list[SimpleTestDocument]]


@pytest.fixture(scope="session", autouse=True)
def _run_migrations() -> None:
    # The schema must exist before SqlEngine.init_engine / app lifespan so
    # setup_onyx() can query it. Copying the template that resets use replaces
    # the database, so it needs an explicit POSTGRES_DB. Otherwise, and with
    # SKIP_RESET, the existing database is migrated in place.
    if (
        not MULTI_TENANT
        and os.environ.get("POSTGRES_DB")
        and os.environ.get("SKIP_RESET", "").lower() != "true"
    ):
        restore_postgres_from_template()
        return

    from alembic import command

    command.upgrade(
        alembic_config("schema_private" if MULTI_TENANT else "alembic"), "head"
    )


@pytest.fixture(scope="session", autouse=True)
def initialize_db(_run_migrations: None) -> None:  # noqa: ARG001
    # Make sure that the db engine is initialized before any tests are run
    SqlEngine.init_engine(
        pool_size=10,
        max_overflow=5,
    )


def _wait_for_celery_workers(expected: int, timeout: float = 90.0) -> None:
    import time

    deadline = time.monotonic() + timeout
    last_count = 0
    while time.monotonic() < deadline:
        try:
            replies = celery_app.control.inspect(timeout=2).ping() or {}
        except Exception:
            replies = {}
        last_count = len(replies)
        if last_count >= expected:
            return
        time.sleep(1)
    raise RuntimeError(
        f"Only {last_count}/{expected} celery workers responded within {timeout}s"
    )


@pytest.fixture(scope="session", autouse=True)
def _start_celery_workers(
    request: pytest.FixtureRequest,
    _run_migrations: None,  # noqa: ARG001
    initialize_db: None,  # noqa: ARG001
) -> Generator[int, None, None]:
    """Spawn the workers and yield how many must answer a ping. _test_client
    waits for them after the API starts, so both boot at the same time."""
    # Spawn the same celery worker fleet supervisord used to run. We need
    # real workers (not eager mode) because the indexing pipeline uses
    # `SimpleJobClient`, which spawns docfetching in a fresh `spawn`-context
    # Python process. That subprocess inherits neither in-memory celery
    # config nor any monkey-patches from this conftest, so it dispatches via
    # the broker. Without real consumers, those tasks pile up forever and
    # every wait_for_indexing_completion / pruning / export test times out.
    # Onyx-lite has no vector DB / indexing pipeline, so spawning the fleet
    # there is pure overhead.
    if DISABLE_VECTOR_DB:
        yield 0
        return

    log_dir = os.path.join(BACKEND_DIR, "log")
    os.makedirs(log_dir, exist_ok=True)

    # onyx isn't installed into the venv, and celery keeps the cwd on
    # sys.path only transiently while importing the app (cwd_in_path). The
    # indexing pipeline's spawn-context children (SimpleJobClient) inherit
    # the worker's sys.path, so without a persistent entry they die with
    # ModuleNotFoundError. PYTHONPATH pins it for the whole worker tree,
    # mirroring the backend Dockerfile's `ENV PYTHONPATH=/app`.
    extra_env: dict[str, str] = {}
    for env in request.config.hook.pytest_celery_worker_extra_env(
        session=request.session
    ):
        extra_env.update(env)
    path_entries = [
        entry
        for entry in (
            extra_env.pop("PYTHONPATH", None),
            BACKEND_DIR,
            os.environ.get("PYTHONPATH"),
        )
        if entry
    ]
    worker_env = {
        **os.environ,
        **extra_env,
        "PYTHONPATH": os.pathsep.join(path_entries),
    }

    processes: list[tuple[str, subprocess.Popen[bytes]]] = []
    log_handles: list[Any] = []
    for app_name in CELERY_WORKER_QUEUES:
        log_path = os.path.join(log_dir, f"celery_worker_{app_name}_debug.log")
        log_file = open(log_path, "ab")
        log_handles.append(log_file)
        cmd = [
            "celery",
            "-A",
            f"onyx.background.celery.versioned_apps.{app_name}",
            "worker",
            f"--hostname={celery_worker_name(app_name)}",
            "--pool=threads",
            # Startup sync and event broadcasts between workers add seconds
            # to boot and nothing in the tests uses them.
            "--without-mingle",
            "--without-gossip",
        ]
        # start_new_session=True puts the worker in its own process group so
        # we can kill the whole tree on teardown (celery spawns helper procs).
        proc = subprocess.Popen(
            cmd,
            cwd=BACKEND_DIR,
            env=worker_env,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        processes.append((app_name, proc))

    # Celery beat fires the periodic scans (check-for-vespa-sync,
    # check-for-pruning, check-for-connector-deletion, ...) that user
    # group sync / pruning / deletion tests poll on. Without beat the
    # tests time out after 300s.
    beat_log_path = os.path.join(log_dir, "celery_beat_debug.log")
    beat_log_file = open(beat_log_path, "ab")
    log_handles.append(beat_log_file)
    beat_proc = subprocess.Popen(
        [
            "celery",
            "-A",
            "onyx.background.celery.versioned_apps.beat",
            "beat",
            "--scheduler=tests.integration.common_utils.beat_scheduler:IntegrationTestScheduler",
            "--loglevel=info",
        ],
        cwd=BACKEND_DIR,
        env=worker_env,
        stdout=beat_log_file,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    processes.append(("beat", beat_proc))

    try:
        # Beat doesn't respond to inspect().ping(); only count workers.
        yield len(CELERY_WORKER_QUEUES)
    finally:
        import signal

        for _, proc in processes:
            if proc.poll() is None:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                except ProcessLookupError:
                    pass
        for _, proc in processes:
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                except ProcessLookupError:
                    pass
        for log_file in log_handles:
            log_file.close()


@pytest.fixture(scope="session", autouse=True)
def _test_client(
    initialize_db: None,  # noqa: ARG001
    _start_celery_workers: int,
) -> Generator[TestClient, None, None]:
    # In-process api_server. Use the versioned dispatcher so MT / EE
    # builds get ee.onyx.main.get_application — that's the one that
    # registers tenant_id_middleware (required to populate
    # CURRENT_TENANT_ID_CONTEXTVAR from the auth cookie in cloud mode).
    # `set_is_ee_if_available()` already ran at onyx.main module
    # load above; the dispatcher hits the lru_cache and resolves to the
    # right implementation.
    # Patch setup_prometheus_metrics to avoid "Duplicated timeseries" if
    # get_application() is ever called more than once in the same process.
    # Use TestClient as a context manager so the real lifespan runs
    # (setup_onyx / file store init / pool metrics).
    get_application = fetch_versioned_implementation(
        module="onyx.main", attribute="get_application"
    )
    with patch("onyx.main.setup_prometheus_metrics"):
        app = get_application()
    with TestClient(app) as test_client:
        if _start_celery_workers:
            _wait_for_celery_workers(expected=_start_celery_workers)
        http_client.set_test_client(test_client)
        try:
            yield test_client
        finally:
            http_client.set_test_client(None)


@pytest.fixture(scope="module")
def streaming_api(_test_client: TestClient) -> Iterator[str]:
    """Serve the initialized application without buffering streaming responses."""
    started = threading.Event()

    class StreamingServer(uvicorn.Server):
        async def startup(self, sockets: list[socket.socket] | None = None) -> None:
            await super().startup(sockets)
            started.set()

    server = StreamingServer(
        uvicorn.Config(
            _test_client.app,
            host="127.0.0.1",
            port=0,
            lifespan="off",
            log_level="warning",
        )
    )
    assert _test_client.portal is not None
    worker = _test_client.portal.start_task_soon(server.serve)
    try:
        assert started.wait(15), "Streaming API did not start"
        port = server.servers[0].sockets[0].getsockname()[1]
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        worker.result(timeout=15)


@pytest.fixture(scope="session", autouse=True)
def seed_dev_license_for_session(initialize_db: None) -> None:  # noqa: ARG001
    # ``reset_postgres`` re-seeds the dev license after every wipe, but tests
    # that don't take the ``reset`` fixture would otherwise hit Enterprise-tier
    # endpoints (e.g. /admin/api-key) with no License row and 402. Seed once at
    # session start; no-op when ONYX_DEV_LICENSE is unset. Skip in multi-tenant
    # mode: License rows live in tenant schemas, and the public-schema session
    # here would seed into the wrong place.
    if MULTI_TENANT:
        return
    with get_session_with_current_tenant() as db_session:
        _seed_dev_license_if_set(db_session)


"""NOTE: for some reason using this seems to lead to misc
`sqlalchemy.exc.OperationalError: (psycopg2.OperationalError) server closed the connection unexpectedly`
errors.

Commenting out till we can get to the bottom of it. For now, just using
instantiate the session directly within the test.
"""


@pytest.fixture
def document_index_client() -> DocumentIndexClient:
    return DocumentIndexClient()


@pytest.fixture
def reset() -> None:
    reset_all()


@pytest.fixture
def new_admin_user(reset: None) -> DATestUser:  # noqa: ARG001
    return UserManager.create(name=ADMIN_USER_NAME)


@pytest.fixture
def admin_user() -> DATestUser:
    try:
        user = UserManager.create(name=ADMIN_USER_NAME)

        # if there are other users for some reason, reset and try again
        if not UserManager.is_admin(user):
            print("Trying to reset")
            reset_all()
            user = UserManager.create(name=ADMIN_USER_NAME)
        return user
    except Exception as e:
        print(f"Failed to create admin user: {e}")

    try:
        user = UserManager.login_as_user(
            DATestUser(
                id="",
                email=build_email("admin_user"),
                password=DEFAULT_PASSWORD,
                headers=GENERAL_HEADERS,
                is_admin=True,
                is_active=True,
            )
        )
        if not UserManager.is_admin(user):
            reset_all()
            user = UserManager.create(name=ADMIN_USER_NAME)
            return user

        return user
    except Exception as e:
        print(f"Failed to create or login as admin user: {e}")

    raise RuntimeError("Failed to create or login as admin user")


@pytest.fixture
def basic_user(
    # make sure the admin user exists first to ensure this new user
    # lands in the Basic group rather than Admin
    admin_user: DATestUser,  # noqa: ARG001
) -> DATestUser:
    try:
        user = UserManager.create(name=BASIC_USER_NAME)

        if user.is_admin:
            raise RuntimeError(
                f"Created user {BASIC_USER_NAME} unexpectedly has admin privileges"
            )

        return user
    except Exception as e:
        print(f"Failed to create basic user, trying to login as existing user: {e}")

        # Try to login as existing basic user
        user = UserManager.login_as_user(
            DATestUser(
                id="",
                email=build_email(BASIC_USER_NAME),
                password=DEFAULT_PASSWORD,
                headers=GENERAL_HEADERS,
                is_admin=False,
                is_active=True,
            )
        )

        if UserManager.is_admin(user):
            raise RuntimeError(
                f"User {BASIC_USER_NAME} unexpectedly has admin privileges"
            )

        return user


@pytest.fixture
def user_factory(
    admin_user: DATestUser,
) -> Generator[Callable[[], DATestUser], None, None]:
    """Create basic users and delete them at teardown.

    Deleting a user also deletes its rows and stored files, such as its
    profile photo.
    """
    created: list[DATestUser] = []

    def _create() -> DATestUser:
        user = UserManager.create()
        created.append(user)
        return user

    yield _create

    for user in created:
        UserManager.set_status(user, False, admin_user)
        http_client.client.request(
            "DELETE",
            f"{API_SERVER_URL}/manage/admin/delete-user",
            json={"user_email": user.email},
            headers=admin_user.headers,
        ).raise_for_status()


@pytest.fixture(scope="session")
def reset_multitenant() -> None:
    """Initialize multi-tenant state once per test session.

    Intentionally avoid per-test resets to speed up the multitenant suite.
    The underlying reset function honors SKIP_RESET to allow CI to disable
    heavy resets entirely.
    """
    reset_all_multitenant()


@pytest.fixture
def usage_only_incognito(admin_user: DATestUser) -> Generator[None, None, None]:
    """Incognito chats for everyone, recorded as usage only: a turn with
    nobody to approve its actions."""
    security_url = f"{API_SERVER_URL}/admin/security"
    response = http_client.client.get(security_url, headers=admin_user.headers)
    response.raise_for_status()
    previous = {
        key: response.json()[key]
        for key in ("incognito_availability", "incognito_record_mode")
    }
    http_client.client.put(
        security_url,
        json={
            "incognito_availability": "everyone",
            "incognito_record_mode": "usage_only",
        },
        headers=admin_user.headers,
    ).raise_for_status()
    yield
    http_client.client.put(
        security_url, json=previous, headers=admin_user.headers
    ).raise_for_status()


@pytest.fixture
def llm_provider(admin_user: DATestUser) -> DATestLLMProvider:
    """The default provider: the mock LLM, answering every turn."""
    return LLMProviderManager.create(user_performing_action=admin_user)


@pytest.fixture(scope="session", autouse=True)
def mock_llm_server() -> Generator[str, None, None]:
    """Serve the mock LLM for the session. Providers that
    `LLMProviderManager.create` makes without an `api_base` use a script that
    answers every turn with the default reply."""
    with run_in_thread() as base_url:
        answer_any_turn = MockLLMScript(base_url, "answer-any-turn")
        set_mock_llm_api_base(answer_any_turn.api_base)
        try:
            yield base_url
        finally:
            set_mock_llm_api_base(None)
            answer_any_turn.close()


@pytest.fixture
def new_mock_llm_script(
    mock_llm_server: str,
) -> Generator[Callable[[], MockLLMScript], None, None]:
    """Make scripts on the mock LLM server for one test. Teardown fails on
    unmatched requests or unused required replies, and deletes the scripts."""
    scripts: list[MockLLMScript] = []

    def make() -> MockLLMScript:
        script = MockLLMScript(mock_llm_server, uuid4().hex)
        scripts.append(script)
        return script

    yield make
    try:
        for script in scripts:
            script.verify()
    finally:
        for script in scripts:
            script.close()


@pytest.fixture
def mock_llm(
    new_mock_llm_script: Callable[[], MockLLMScript], admin_user: DATestUser
) -> Generator[MockLLMScript, None, None]:
    """Make a new script on the mock LLM server the default LLM for one test.
    Teardown restores the previous default provider."""
    script = new_mock_llm_script()
    previous_default = LLMProviderManager.get_default_model(admin_user)
    provider = LLMProviderManager.create(admin_user, api_base=script.api_base)

    yield script

    # With no previous default, the mock provider stays the default, so the
    # delete is forced.
    if previous_default is not None:
        LLMProviderManager.set_default(previous_default, admin_user)
    LLMProviderManager.delete(
        provider, user_performing_action=admin_user, force=previous_default is None
    )


@pytest.fixture
def claude_mock_llm(
    mock_llm: MockLLMScript, admin_user: DATestUser
) -> Generator[DATestLLMProvider, None, None]:
    """A provider of a Claude-named model on the test's mock LLM script, beside
    the default. Chats that pick it get the Claude tool family."""
    provider = LLMProviderManager.create(
        admin_user,
        api_base=mock_llm.api_base,
        default_model_name=CLAUDE_MOCK_LLM_MODEL_NAME,
        set_as_default=False,
    )
    yield provider
    LLMProviderManager.delete(provider, user_performing_action=admin_user)


@pytest.fixture
def mock_llm_of_family(
    request: pytest.FixtureRequest,
) -> Callable[[ToolFamily], DATestLLMProvider | None]:
    """The mock LLM provider whose model gets a tool family: `claude_mock_llm`
    for ToolFamily.CLAUDE, or None for the default mock model, which gets
    ToolFamily.OPENAI."""

    def provider(family: ToolFamily) -> DATestLLMProvider | None:
        if family is ToolFamily.OPENAI:
            return None
        return request.getfixturevalue("claude_mock_llm")

    return provider


@pytest.fixture
def api_key(admin_user: DATestUser) -> DATestAPIKey:
    return APIKeyManager.create(user_performing_action=admin_user)


@pytest.fixture
def image_generation_config(
    admin_user: DATestUser,
) -> DATestImageModel:
    """Select an image model on a new provider and make it the default."""
    return ImageModelManager.create(
        user_performing_action=admin_user,
        is_default=True,
    )


@pytest.fixture
def document_builder(admin_user: DATestUser) -> DocumentBuilderType:
    # HACK: Avoid importing generated OpenAPI client modules unless this fixture is used.
    from tests.integration.common_utils.managers.cc_pair import CCPairManager

    admin_group = UserGroupManager.get_default(
        user_performing_action=admin_user, name="Admin"
    )
    api_key: DATestAPIKey = APIKeyManager.create(
        user_performing_action=admin_user,
        group_ids=[admin_group.id],
    )

    # create connector
    cc_pair_1 = CCPairManager.create_from_scratch(
        source=DocumentSource.INGESTION_API,
        user_performing_action=admin_user,
    )

    def _document_builder(contents: list[str]) -> list[SimpleTestDocument]:
        # seed documents
        docs: list[SimpleTestDocument] = [
            DocumentManager.seed_doc_with_content(
                cc_pair=cc_pair_1,
                content=content,
                api_key=api_key,
            )
            for content in contents
        ]

        return docs

    return _document_builder


_INTEGRATION_DIR = Path(__file__).parent


def _imports_mock(source: str) -> bool:
    """Report whether the module imports unittest.mock, in any spelling.

    Parsed rather than pattern-matched so that a docstring quoting the rule is
    not mistaken for a violation, and so that a parenthesized import still
    counts. It does not follow ``import unittest`` to a later ``unittest.mock``
    attribute access; the check is a signpost, not a sandbox.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        # pytest reports the syntax error itself; nothing useful to add here.
        return False

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(alias.name == "unittest.mock" for alias in node.names):
                return True
        elif isinstance(node, ast.ImportFrom):
            if node.module == "unittest.mock":
                return True
            if node.module == "unittest" and any(
                alias.name == "mock" for alias in node.names
            ):
                return True
    return False


def pytest_addhooks(pluginmanager: pytest.PytestPluginManager) -> None:
    from tests.integration import worker_env_hooks

    pluginmanager.add_hookspecs(worker_env_hooks)


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Fail collection if an integration test mocks the code under test.

    Integration tests are the black-box tier: they drive the product through its
    real API and assert on observable behavior. Reaching inside with
    ``unittest.mock`` turns them into external-dependency-unit tests wearing the
    wrong hat, and that used to be caught only by a reviewer noticing the import.
    """
    offenders: set[str] = set()
    checked: set[Path] = set()

    for item in items:
        path = getattr(item, "path", None)  # ods: ignore[getattr]
        if path is None or path in checked:
            continue
        checked.add(path)

        try:
            rel = path.relative_to(_INTEGRATION_DIR).as_posix()
        except ValueError:
            continue

        try:
            source = path.read_text(encoding="utf-8")
        except OSError:
            continue
        if _imports_mock(source):
            offenders.add(rel)

    if offenders:
        listed = "\n".join(f"  tests/integration/{name}" for name in sorted(offenders))
        raise pytest.UsageError(
            "Integration tests must not import unittest.mock — they drive the "
            "product through its real API and cannot mock it:\n"
            f"{listed}\n"
            "Move the test to backend/tests/external_dependency_unit/ (where "
            "mocking is allowed and functions are called directly), or rewrite "
            "it to assert on observable API behavior."
        )


def pytest_runtest_logstart(
    nodeid: str,
    location: tuple[str, int | None, str],  # noqa: ARG001
) -> None:
    print(f"\nTest start: {nodeid}")


def pytest_runtest_logfinish(
    nodeid: str,
    location: tuple[str, int | None, str],  # noqa: ARG001
) -> None:
    print(f"\nTest end: {nodeid}")
