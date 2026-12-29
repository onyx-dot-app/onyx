"""Hooks that a test folder's conftest.py implements to change the Celery
workers and beat that the integration session starts."""

import pytest


@pytest.hookspec
def pytest_celery_worker_extra_env(session: pytest.Session) -> dict[str, str] | None:
    """Environment variables to add for the workers, which start after
    collection. pytest calls this only for the conftest files of collected
    folders, so a folder that does not run sets nothing. A ``PYTHONPATH``
    value goes in front of the workers' own path."""
