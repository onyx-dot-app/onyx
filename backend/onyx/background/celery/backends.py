"""Celery result backends that send a task without a subscription to its result.

Celery's Redis backend subscribes to the result of each task that a process
sends, and ends the subscription only when the process reads the result. Onyx
never waits for a result, so the subscriptions only added up. They also made a
lost connection dangerous: Celery then replaces its subscriber, and redis-py
before 6.4 can lock itself out of its connection pool when the garbage collector
removes the old one (redis/redis-py#3081). The sending thread hangs for ever.
"""

from typing import Any

from celery.backends.redis import RedisBackend, SentinelBackend


class NoSubscribeRedisBackend(RedisBackend):
    def on_task_call(self, producer: Any, task_id: str) -> None:
        pass


class NoSubscribeSentinelBackend(SentinelBackend):
    def on_task_call(self, producer: Any, task_id: str) -> None:
        pass
