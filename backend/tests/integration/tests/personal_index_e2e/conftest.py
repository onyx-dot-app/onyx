"""The personal index end-to-end tests run against one mock Google Drive
server for the session. The API runs in the test process; the Celery workers
start after collection and get the mock through the worker env hook."""

import os
import subprocess
from collections.abc import Iterator

import httpx
import pytest
from scripts.benchmark_google_drive_connector import start_mock_server

from tests.integration.common_utils.personal_index_e2e import (
    DEFAULT_CORPUS,
    MockDrive,
    World,
    build_world,
    loopback_oauth_allowed,
)
from tests.integration.common_utils.personal_index_e2e_source import (
    MockSource,
    start_mock_connector_server,
)
from tests.integration.common_utils.test_models import DATestUser
from tests.integration.mock_services.mock_google_drive_server.mock_gdrive.patch_onyx import (
    point_onyx_at_mock,
    process_env_for_mock,
)

_mock_server: tuple[subprocess.Popen[bytes], str] | None = None
_mock_source_server: tuple[subprocess.Popen[bytes], str, int] | None = None


def _ee() -> bool:
    return os.environ.get("RUN_EE_TESTS", "").lower() == "true"


def _mock_drive_url() -> str:
    global _mock_server
    if _mock_server is None:
        _mock_server = start_mock_server(
            {"corpus": DEFAULT_CORPUS, "latency": {"enabled": False}}
        )
    return _mock_server[1]


def pytest_celery_worker_extra_env(
    session: pytest.Session,  # noqa: ARG001
) -> dict[str, str] | None:
    if not _ee():
        return None
    return process_env_for_mock(_mock_drive_url())


def pytest_sessionfinish(session: pytest.Session) -> None:  # noqa: ARG001
    for server in (_mock_server, _mock_source_server):
        if server is not None:
            process = server[0]
            process.terminate()
            process.wait(timeout=30)


@pytest.fixture
def mock_source() -> Iterator[MockSource]:
    """The mock connector server, started once for the session, with no
    state. The workers reach it on loopback through the template config."""
    global _mock_source_server
    if _mock_source_server is None:
        _mock_source_server = start_mock_connector_server()
    _, host, port = _mock_source_server
    source = MockSource(host, port)
    source.reset()
    yield source
    source.reset()


@pytest.fixture(autouse=True)
def _reset_first(reset: None) -> None:  # noqa: ARG001
    """Reset before the user fixtures run, so the reset never deletes the
    users that a test asked for."""


@pytest.fixture
def drive() -> Iterator[MockDrive]:
    """The mock with the default corpus and no run state: no tokens,
    sign-ins, access changes, calls or stats."""
    url = _mock_drive_url()
    with (
        point_onyx_at_mock(url),
        httpx.Client(base_url=url, timeout=30) as http,
    ):
        mock = MockDrive(url, http)
        mock.configure({"oauth": {"access_token_lifetime_s": 3600}})
        mock.regenerate(DEFAULT_CORPUS)
        yield mock
        mock.reset_state()


@pytest.fixture
def loopback_oauth(admin_user: DATestUser) -> Iterator[None]:
    with loopback_oauth_allowed(admin_user):
        yield


@pytest.fixture
def world(
    admin_user: DATestUser,
    drive: MockDrive,
    loopback_oauth: None,  # noqa: ARG001
) -> World:
    return build_world(admin_user, drive)
