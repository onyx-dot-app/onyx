"""A Celery broker for tests that run a worker. It touches only its own keys, so
it can share a Redis database with a live stack."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import NamedTuple
from uuid import uuid4

import pytest
from celery import Celery

# no-direct-redis: allow client for the Celery broker database
from redis import Redis

from onyx.background.celery.configs.base import (
    USE_SENTINEL,
    broker_transport_options,
    broker_url,
)
from onyx.redis.tenant_redis_client import TenantRedisClient


class PrivateBroker(NamedTuple):
    app: Celery
    redis: Redis
    # Before each key and channel of the app: queues, unacked messages, bindings
    # and the control channel.
    key_prefix: str


@contextmanager
def private_broker(name: str) -> Iterator[PrivateBroker]:
    if USE_SENTINEL:
        pytest.skip("The test needs a direct Redis broker URL")
    namespace = f"{name}_{uuid4().hex}"
    key_prefix = f"{namespace}:"
    app = Celery(name, broker=broker_url, set_as_current=False)
    app.conf.broker_transport_options = {
        **broker_transport_options,
        "global_keyprefix": key_prefix,
    }
    r = Redis.from_url(broker_url)
    try:
        yield PrivateBroker(app, r, key_prefix)
    finally:
        TenantRedisClient(namespace, r).delete_namespace(count=1000)
        r.close()
