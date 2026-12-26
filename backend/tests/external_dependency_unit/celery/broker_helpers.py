"""A broker URL on its own Redis database, for tests that run a worker."""

from urllib.parse import urlsplit, urlunsplit

import pytest

from onyx.background.celery.configs.base import broker_url


def broker_url_for_db(db: int) -> str:
    parts = urlsplit(broker_url)
    if parts.scheme not in ("redis", "rediss"):
        pytest.skip("The test needs a direct Redis broker URL")
    return urlunsplit(parts._replace(path=f"/{db}"))
