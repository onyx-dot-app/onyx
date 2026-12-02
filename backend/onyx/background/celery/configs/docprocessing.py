from kombu import Exchange, Queue

import onyx.background.celery.configs.base as shared_config
from onyx.configs.app_configs import CELERY_WORKER_DOCPROCESSING_CONCURRENCY
from onyx.configs.constants import CELERY_WORKER_QUEUES

broker_url = shared_config.broker_url
broker_connection_retry_on_startup = shared_config.broker_connection_retry_on_startup
broker_pool_limit = shared_config.broker_pool_limit
broker_transport_options = shared_config.broker_transport_options
broker_use_ssl = shared_config.broker_use_ssl

redis_socket_keepalive = shared_config.redis_socket_keepalive
redis_retry_on_timeout = shared_config.redis_retry_on_timeout
redis_backend_health_check_interval = shared_config.redis_backend_health_check_interval
redis_backend_use_ssl = shared_config.redis_backend_use_ssl

result_backend = shared_config.result_backend
result_backend_transport_options = shared_config.result_backend_transport_options
result_expires = shared_config.result_expires  # 86400 seconds is the default

task_default_priority = shared_config.task_default_priority
task_acks_late = shared_config.task_acks_late
# The shape of the queue that Celery creates for a name it does not know, so
# producers and workers bind the same exchange.
task_queues = [
    Queue(name, Exchange(name), routing_key=name)
    for name in CELERY_WORKER_QUEUES["docprocessing"]
]

# Indexing worker specific ... this lets us track the transition to STARTED in redis
# We don't currently rely on this but it has the potential to be useful and
# indexing tasks are not high volume

# we don't turn this on yet because celery occasionally runs tasks more than once
# which means a duplicate run might change the task state unexpectedly
# task_track_started = True

worker_concurrency = CELERY_WORKER_DOCPROCESSING_CONCURRENCY
worker_pool = "threads"
worker_prefetch_multiplier = 1
