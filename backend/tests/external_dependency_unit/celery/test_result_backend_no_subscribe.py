"""A process that sends a task makes no subscription to its result, and results can
still be stored and read."""

from typing import cast
from uuid import uuid4

from celery import Celery, states
from celery.backends.redis import RedisBackend

from onyx.background.celery.configs import client


def test_send_makes_no_subscription_and_results_stay_readable() -> None:
    app = Celery("test_result_backend", set_as_current=False)
    app.config_from_object(client)
    # The messages must not reach the workers of a live stack.
    app.conf.update(broker_url="memory://", broker_transport_options={})
    backend = cast(RedisBackend, app.backend)

    task_id = f"test_result_backend_{uuid4().hex}"
    result = app.send_task("test_result_backend_task", task_id=task_id)
    try:
        channel = backend.get_key_for_task(task_id)
        assert backend.client.pubsub_numsub(channel) == [(channel, 0)]

        assert result.state == states.PENDING
        backend.store_result(task_id, None, states.SUCCESS)
        assert result.state == states.SUCCESS
    finally:
        backend.client.delete(backend.get_key_for_task(task_id))
