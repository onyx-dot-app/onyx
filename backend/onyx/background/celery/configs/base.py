# docs: https://docs.celeryq.dev/en/stable/userguide/configuration.html
import urllib.parse

from kombu import Exchange, Queue

from onyx.configs.app_configs import (
    CELERY_BROKER_POOL_LIMIT,
    CELERY_RESULT_EXPIRES,
    EMBEDDING_RATE_LIMIT_MAX_WAIT_SECONDS,
    REDIS_DB_NUMBER_CELERY,
    REDIS_DB_NUMBER_CELERY_RESULT_BACKEND,
    REDIS_HEALTH_CHECK_INTERVAL,
    REDIS_HOST,
    REDIS_PASSWORD,
    REDIS_PORT,
    REDIS_SENTINEL_HOSTS,
    REDIS_SENTINEL_MASTER_NAME,
    REDIS_SENTINEL_PASSWORD,
    REDIS_SSL,
    REDIS_SSL_CA_CERTS,
    REDIS_SSL_CERT_REQS,
    REDIS_SSL_CERTFILE,
    REDIS_SSL_CHECK_HOSTNAME,
    REDIS_SSL_KEYFILE,
    USE_REDIS_IAM_AUTH,
)
from onyx.configs.constants import (
    CELERY_WORKER_QUEUES,
    REDIS_SOCKET_KEEPALIVE_OPTIONS,
    OnyxCeleryPriority,
    OnyxCeleryWorker,
)

CELERY_SEPARATOR = ":"

CELERY_PASSWORD_PART = ""
if REDIS_PASSWORD:
    CELERY_PASSWORD_PART = ":" + urllib.parse.quote(REDIS_PASSWORD, safe="") + "@"

REDIS_SCHEME = "redis"

SSL_QUERY_PARAMS = ""
if REDIS_SSL and not USE_REDIS_IAM_AUTH:
    REDIS_SCHEME = "rediss"
    SSL_QUERY_PARAMS = (
        f"?ssl_cert_reqs={REDIS_SSL_CERT_REQS}"
        f"&ssl_check_hostname={str(REDIS_SSL_CHECK_HOSTNAME).lower()}"
    )
    if REDIS_SSL_CA_CERTS:
        SSL_QUERY_PARAMS += f"&ssl_ca_certs={REDIS_SSL_CA_CERTS}"
    # Client certificate for mutual TLS — the broker URL is how the Celery
    # workers get their Redis SSL config, so they need this too. Percent-encode
    # the paths (like REDIS_PASSWORD above) so URL-special characters in a path
    # can't corrupt the query string.
    if REDIS_SSL_CERTFILE and REDIS_SSL_KEYFILE:
        SSL_QUERY_PARAMS += (
            f"&ssl_certfile={urllib.parse.quote(REDIS_SSL_CERTFILE, safe='')}"
            f"&ssl_keyfile={urllib.parse.quote(REDIS_SSL_KEYFILE, safe='')}"
        )

# Redis Sentinel (HA): Celery/kombu use one `sentinel://` URL per node, the
# master name in transport options, and `broker_use_ssl` for TLS. The URL
# password authenticates the master/replica; sentinel-node auth + TLS go in
# `sentinel_kwargs`.
USE_SENTINEL = bool(REDIS_SENTINEL_HOSTS)
_SENTINEL_USE_SSL = REDIS_SSL and not USE_REDIS_IAM_AUTH


def _redis_ssl_settings() -> dict[str, str | bool]:
    settings: dict[str, str | bool] = {
        "ssl_cert_reqs": REDIS_SSL_CERT_REQS,
        "ssl_check_hostname": REDIS_SSL_CHECK_HOSTNAME,
    }
    if REDIS_SSL_CA_CERTS:
        settings["ssl_ca_certs"] = REDIS_SSL_CA_CERTS
    if REDIS_SSL_CERTFILE and REDIS_SSL_KEYFILE:
        settings["ssl_certfile"] = REDIS_SSL_CERTFILE
        settings["ssl_keyfile"] = REDIS_SSL_KEYFILE
    return settings


def _sentinel_url(db: int) -> str:
    """Build the `;`-separated Sentinel URL for one Redis db.

    The db goes on every node. Celery reads the db from the first URL in the
    list and kombu reads it from the primary URL, so a db on the last node only
    is dropped and both silently fall back to db 0.
    """
    return ";".join(
        f"sentinel://{CELERY_PASSWORD_PART}{host}:{port}/{db}"
        for host, port in REDIS_SENTINEL_HOSTS
    )


_SENTINEL_TRANSPORT_OPTIONS: dict = {}
# Celery TLS settings for the Sentinel data connections. Always defined (empty =
# no SSL, matching Celery's default) so they're not conditionally-present module
# globals.
broker_use_ssl: dict[str, str | bool] = {}
redis_backend_use_ssl: dict[str, str | bool] = {}
if USE_SENTINEL:
    _SENTINEL_TRANSPORT_OPTIONS["master_name"] = REDIS_SENTINEL_MASTER_NAME
    _sentinel_kwargs: dict = {}
    if REDIS_SENTINEL_PASSWORD:
        _sentinel_kwargs["password"] = REDIS_SENTINEL_PASSWORD
    if _SENTINEL_USE_SSL:
        # sentinel_kwargs are redis-py connection kwargs, so they need the
        # explicit `ssl` flag to actually negotiate TLS (the cert settings are
        # inert without it). broker_use_ssl below is a Celery setting whose mere
        # presence enables TLS, so it must NOT carry the `ssl` key.
        _sentinel_kwargs.update(_redis_ssl_settings())
        _sentinel_kwargs["ssl"] = True
    if _sentinel_kwargs:
        _SENTINEL_TRANSPORT_OPTIONS["sentinel_kwargs"] = _sentinel_kwargs
    if _SENTINEL_USE_SSL:
        broker_use_ssl = _redis_ssl_settings()
        redis_backend_use_ssl = _redis_ssl_settings()

# region Broker settings
# example celery_broker_url: "redis://:password@localhost:6379/15"
if USE_SENTINEL:
    broker_url = _sentinel_url(REDIS_DB_NUMBER_CELERY)
else:
    broker_url = f"{REDIS_SCHEME}://{CELERY_PASSWORD_PART}{REDIS_HOST}:{REDIS_PORT}/{REDIS_DB_NUMBER_CELERY}{SSL_QUERY_PARAMS}"

broker_connection_retry_on_startup = True
broker_pool_limit = CELERY_BROKER_POOL_LIMIT

# redis broker settings
# https://docs.celeryq.dev/projects/kombu/en/stable/reference/kombu.transport.redis.html
broker_transport_options = {
    "priority_steps": list(range(len(OnyxCeleryPriority))),
    "sep": CELERY_SEPARATOR,
    # kombu reads every queue's higher priority before any queue's lower one,
    # whatever the strategy. The strategy orders the queues of one priority.
    # "priority" keeps the order of a set (active_queues), which is random for
    # each worker process and never changes, so on some workers one busy queue
    # held off another queue of the same priority for hours. "round_robin"
    # moves the queue it just read to the end.
    "queue_order_strategy": "round_robin",
    "retry_on_timeout": True,
    "health_check_interval": REDIS_HEALTH_CHECK_INTERVAL,
    "socket_keepalive": True,
    "socket_keepalive_options": REDIS_SOCKET_KEEPALIVE_OPTIONS,
    # Unacked (acks_late) tasks are redelivered after this long. Long-running
    # tasks (docfetching, docprocessing, pruning, permission syncs) ack on
    # receipt instead; this bound covers the acks_late tasks that remain, with
    # the embedding rate-limit wait plus an hour as headroom.
    "visibility_timeout": EMBEDDING_RATE_LIMIT_MAX_WAIT_SECONDS + 60 * 60,
}
if USE_SENTINEL:
    broker_transport_options.update(_SENTINEL_TRANSPORT_OPTIONS)
# endregion

# redis backend settings
# https://docs.celeryq.dev/en/stable/userguide/configuration.html#redis-backend-settings

redis_socket_keepalive = True
redis_retry_on_timeout = True
redis_backend_health_check_interval = REDIS_HEALTH_CHECK_INTERVAL


task_default_priority = OnyxCeleryPriority.MEDIUM
task_acks_late = True

# region Task result backend settings
# It's possible we don't even need celery's result backend, in which case all of the optimization below
# might be irrelevant
result_backend_transport_options: dict = {}
# Celery reads the class before the "+" and gives it the URL after it. Without ":"
# and "_" the whole value is a valid URL, so Celery can hide the password in it.
_RESULT_BACKENDS = "onyx.background.celery.backends"
if USE_SENTINEL:
    result_backend = (
        f"{_RESULT_BACKENDS}.NoSubscribeSentinelBackend+"
        f"{_sentinel_url(REDIS_DB_NUMBER_CELERY_RESULT_BACKEND)}"
    )
    result_backend_transport_options = _SENTINEL_TRANSPORT_OPTIONS
else:
    result_backend = f"{_RESULT_BACKENDS}.NoSubscribeRedisBackend+{REDIS_SCHEME}://{CELERY_PASSWORD_PART}{REDIS_HOST}:{REDIS_PORT}/{REDIS_DB_NUMBER_CELERY_RESULT_BACKEND}{SSL_QUERY_PARAMS}"
result_expires = CELERY_RESULT_EXPIRES  # 86400 seconds is the default
# endregion

# Leaving this to the default of True may cause double logging since both our own app
# and celery think they are controlling the logger.
# TODO: Configure celery's logger entirely manually and set this to False
# worker_hijack_root_logger = False

# region Notes on serialization performance
# Option 0: Defaults (json serializer, no compression)
# about 1.5 KB per queued task. 1KB in queue, 400B for result, 100 as a child entry in generator result


# Option 2: this significantly reduces the size of the result for generator tasks since the list of children
# can be large. small tasks change very little
# def pickle_bz2_encoder(data):
#     return bz2.compress(pickle.dumps(data))


# task_serializer = "pickle-bzip2"
# result_serializer = "pickle-bzip2"
# accept_content=["pickle", "pickle-bzip2"]
# endregion


def worker_task_queues(worker: OnyxCeleryWorker) -> list[Queue]:
    """The task_queues of a worker config, from CELERY_WORKER_QUEUES."""
    # The shape of the queue that Celery creates for a name it does not know, so
    # producers and workers bind the same exchange.
    return [
        Queue(name, Exchange(name), routing_key=name)
        for name in CELERY_WORKER_QUEUES[worker]
    ]
