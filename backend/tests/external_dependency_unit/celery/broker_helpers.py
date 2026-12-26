"""A broker URL on its own Redis database, for tests that run a worker."""

from urllib.parse import urlsplit, urlunsplit

import pytest

from onyx.background.celery.configs.base import broker_url
from onyx.configs.app_configs import (
    REDIS_DB_NUMBER,
    REDIS_DB_NUMBER_CELERY,
    REDIS_DB_NUMBER_CELERY_RESULT_BACKEND,
)


def broker_url_for_db(db: int) -> str:
    """The callers empty this database, so it must not hold the data of Onyx."""
    if db in (
        REDIS_DB_NUMBER,
        REDIS_DB_NUMBER_CELERY,
        REDIS_DB_NUMBER_CELERY_RESULT_BACKEND,
    ):
        pytest.fail(f"Onyx uses Redis database {db}, which this test empties")
    parts = urlsplit(broker_url)
    if parts.scheme not in ("redis", "rediss"):
        pytest.skip("The test needs a direct Redis broker URL")
    return urlunsplit(parts._replace(path=f"/{db}"))
