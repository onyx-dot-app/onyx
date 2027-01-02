from unittest.mock import patch

import redis

import onyx.redis.redis_pool as redis_pool
from onyx.redis.iam_auth import configure_sync_redis_iam_auth


def test_sync_iam_pool_uses_native_ssl_kwargs() -> None:
    """The sync IAM pool must hand redis-py native ssl_* kwargs.

    ``redis.SSLConnection`` takes no ``ssl_context``, so the pool raised
    ``TypeError: AbstractConnection.__init__() got an unexpected keyword
    argument 'ssl_context'`` on the first command, before it connected.
    """
    with (
        patch.object(redis_pool, "USE_REDIS_IAM_AUTH", True),
        patch.object(redis_pool, "REDIS_SENTINEL_HOSTS", None),
    ):
        pool = redis_pool.RedisPool.create_pool(host="127.0.0.1", port=6379, db=0)

    kwargs = pool.connection_kwargs
    assert "ssl_context" not in kwargs
    assert "ssl" not in kwargs  # an async-client selector; the sync class rejects it
    assert kwargs["ssl_cert_reqs"] == "required"
    assert kwargs["ssl_check_hostname"] is True
    assert kwargs.get("password") is None

    # Regression guard: redis-py forwards these to SSLConnection when it opens
    # a connection, which is where the ssl_context TypeError used to surface.
    redis.SSLConnection(
        host="127.0.0.1",
        port=6379,
        ssl_cert_reqs=kwargs["ssl_cert_reqs"],
        ssl_check_hostname=kwargs["ssl_check_hostname"],
    )


def test_sync_iam_helper_drops_password_and_keeps_verification() -> None:
    kwargs: dict = {"host": "127.0.0.1", "password": "secret"}
    configure_sync_redis_iam_auth(kwargs)

    assert "password" not in kwargs
    assert "ssl" not in kwargs
    assert kwargs["ssl_cert_reqs"] == "required"
    assert kwargs["ssl_check_hostname"] is True
