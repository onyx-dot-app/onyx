import time
from datetime import datetime
from typing import cast
from uuid import uuid4

from celery import Celery
from pydantic import BaseModel
from redis.lock import Lock as RedisLock
from sqlalchemy.orm import Session

from onyx.configs.app_configs import (
    DOCUMENT_CLEANUP_BATCH_SIZE,
    PRUNE_FAILURE_BACKOFF_SECONDS,
)
from onyx.configs.constants import (
    CELERY_DOCUMENT_CLEANUP_TASK_EXPIRES,
    CELERY_GENERIC_BEAT_LOCK_TIMEOUT,
    CELERY_PRUNING_LOCK_TIMEOUT,
    OnyxCeleryPriority,
    OnyxCeleryQueues,
    OnyxCeleryTask,
    OnyxRedisConstants,
)
from onyx.db.connector_credential_pair import get_connector_credential_pair_from_id
from onyx.redis.redis_pool import SCAN_ITER_COUNT_DEFAULT
from onyx.redis.tenant_redis_client import TenantRedisClient


def send_document_cleanup_task(
    celery_app: Celery,
    *,
    task_id: str,
    document_ids: list[str],
    connector_id: int,
    credential_id: int,
    tenant_id: str,
    prune_cc_pair_id: int | None,
) -> None:
    """Queues the removal of the pair's rows for ``document_ids``: a document
    that no other pair links is deleted. ``prune_cc_pair_id`` counts the
    failed documents for that pair's prune."""
    celery_app.send_task(
        OnyxCeleryTask.DOCUMENT_BATCH_BY_CC_PAIR_CLEANUP_TASK,
        kwargs={
            "document_ids": document_ids,
            "connector_id": connector_id,
            "credential_id": credential_id,
            "tenant_id": tenant_id,
            "prune_cc_pair_id": prune_cc_pair_id,
        },
        queue=OnyxCeleryQueues.CONNECTOR_DELETION,
        task_id=task_id,
        priority=OnyxCeleryPriority.MEDIUM,
        ignore_result=True,
        expires=CELERY_DOCUMENT_CLEANUP_TASK_EXPIRES,
    )


class RedisConnectorPrunePayload(BaseModel):
    id: str
    submitted: datetime
    started: datetime | None
    celery_task_id: str | None
    # The pair's prune_requested_at when this prune was dispatched. Its
    # success clears that request only.
    prune_requested_at: datetime | None = None


class RedisConnectorPrune:
    """Manages interactions with redis for pruning tasks. Should only be accessed
    through RedisConnector."""

    PREFIX = "connectorpruning"

    FENCE_PREFIX = f"{PREFIX}_fence"
    FENCE_TTL = 7 * 24 * 60 * 60

    GENERATORTASK_PREFIX = f"{PREFIX}+generator"
    GENERATOR_PROGRESS_PREFIX = PREFIX + "_generator_progress"
    GENERATOR_COMPLETE_PREFIX = PREFIX + "_generator_complete"

    TASKSET_PREFIX = f"{PREFIX}_taskset"
    TASKSET_TTL = FENCE_TTL
    SUBTASK_PREFIX = f"{PREFIX}+sub"

    # used to signal the overall workflow is still active
    # it's impossible to get the exact state of the system at a single point in time
    # so we need a signal with a TTL to bridge gaps in our checks
    ACTIVE_PREFIX = PREFIX + "_active"
    ACTIVE_TTL = CELERY_PRUNING_LOCK_TIMEOUT * 2

    # Set on prune failure; survives reset(). While present, the scheduled beat
    # skips re-dispatching this cc_pair, so a failing prune can't re-fire and flood.
    FAILURE_BACKOFF_PREFIX = PREFIX + "_failure_backoff"
    FAILURE_BACKOFF_TTL = PRUNE_FAILURE_BACKOFF_SECONDS

    # Set when the generator throws after fan-out (fence kept); the monitor reads
    # it to record the prune FAILED instead of falsely advancing last_pruned.
    GENERATOR_FAILED_PREFIX = PREFIX + "_generator_failed"

    # Number of documents whose cleanup still failed after its last retry.
    FAILED_DOCS_PREFIX = PREFIX + "_failed_docs"

    def __init__(self, tenant_id: str, id: int, redis: TenantRedisClient) -> None:
        self.tenant_id: str = tenant_id
        self.id = id
        self.redis = redis

        self.fence_key: str = f"{self.FENCE_PREFIX}_{id}"
        self.generator_task_key = f"{self.GENERATORTASK_PREFIX}_{id}"
        self.generator_progress_key = f"{self.GENERATOR_PROGRESS_PREFIX}_{id}"
        self.generator_complete_key = f"{self.GENERATOR_COMPLETE_PREFIX}_{id}"

        self.taskset_key = f"{self.TASKSET_PREFIX}_{id}"

        self.subtask_prefix: str = f"{self.SUBTASK_PREFIX}_{id}"
        self.active_key = f"{self.ACTIVE_PREFIX}_{id}"
        self.failure_backoff_key = f"{self.FAILURE_BACKOFF_PREFIX}_{id}"
        self.generator_failed_key = f"{self.GENERATOR_FAILED_PREFIX}_{id}"
        self.failed_docs_key = f"{self.FAILED_DOCS_PREFIX}_{id}"

    def taskset_clear(self) -> None:
        self.redis.delete(self.taskset_key)

    def generator_clear(self) -> None:
        self.redis.delete(self.generator_progress_key)
        self.redis.delete(self.generator_complete_key)
        self.redis.delete(self.generator_failed_key)
        self.redis.delete(self.failed_docs_key)

    def get_remaining(self) -> int:
        return self.redis.scard(self.taskset_key)

    def get_active_task_count(self) -> int:
        """Count of active pruning tasks"""
        return len(self.get_active_cc_pair_ids())

    def get_active_cc_pair_ids(self) -> list[int]:
        """The pairs with an active prune fence in the tenant."""
        cc_pair_ids: list[int] = []
        for key in self.redis.sscan_iter(
            OnyxRedisConstants.ACTIVE_FENCES,
            RedisConnectorPrune.FENCE_PREFIX + "*",
            count=SCAN_ITER_COUNT_DEFAULT,
        ):
            key_str = key.decode("utf-8") if isinstance(key, bytes) else str(key)
            cc_pair_ids.append(int(key_str.rsplit("_", 1)[-1]))
        return cc_pair_ids

    @property
    def fenced(self) -> bool:
        return bool(self.redis.exists(self.fence_key))

    @property
    def payload(self) -> RedisConnectorPrunePayload | None:
        fence_bytes = cast(bytes, self.redis.get(self.fence_key))
        if fence_bytes is None:
            return None

        fence_str = fence_bytes.decode("utf-8")
        payload = RedisConnectorPrunePayload.model_validate_json(fence_str)

        return payload

    def set_fence(
        self,
        payload: RedisConnectorPrunePayload | None,
    ) -> None:
        if not payload:
            self.redis.srem(OnyxRedisConstants.ACTIVE_FENCES, self.fence_key)
            self.redis.delete(self.fence_key)
            return

        self.redis.set(self.fence_key, payload.model_dump_json(), ex=self.FENCE_TTL)
        self.redis.sadd(OnyxRedisConstants.ACTIVE_FENCES, self.fence_key)

    def set_active(self) -> None:
        """This sets a signal to keep the permissioning flow from getting cleaned up within
        the expiration time.

        The slack in timing is needed to avoid race conditions where simply checking
        the celery queue and task status could result in race conditions."""
        self.redis.set(self.active_key, 0, ex=self.ACTIVE_TTL)

    def active(self) -> bool:
        return bool(self.redis.exists(self.active_key))

    def set_failure_backoff(self) -> None:
        """Record a prune failure so the beat skips re-dispatching this cc_pair
        until it expires. Survives reset(); cleared by reset_all() on startup."""
        self.redis.set(self.failure_backoff_key, 1, ex=self.FAILURE_BACKOFF_TTL)

    @property
    def in_failure_backoff(self) -> bool:
        return bool(self.redis.exists(self.failure_backoff_key))

    def clear_failure_backoff(self) -> None:
        self.redis.delete(self.failure_backoff_key)

    def set_generator_failed(self) -> None:
        """Mark that the generator threw after fan-out so the monitor records the
        finalized prune as FAILED instead of advancing last_pruned."""
        self.redis.set(self.generator_failed_key, 1, ex=self.FENCE_TTL)

    @property
    def generator_failed(self) -> bool:
        return bool(self.redis.exists(self.generator_failed_key))

    def increment_failed_docs(self, count: int) -> None:
        self.redis.incrby(self.failed_docs_key, count)
        self.redis.expire(self.failed_docs_key, self.FENCE_TTL)

    @property
    def failed_docs(self) -> int:
        value = self.redis.get(self.failed_docs_key)
        return int(value) if value is not None else 0

    @property
    def generator_complete(self) -> int | None:
        """the fence payload is an int representing the number of docs queued
        for pruning ... just after the generator completes."""
        fence_bytes = self.redis.get(self.generator_complete_key)
        if fence_bytes is None:
            return None

        return int(fence_bytes)

    @generator_complete.setter
    def generator_complete(self, payload: int | None) -> None:
        """Set the payload to an int to set the fence, otherwise if None it will
        be deleted"""
        if payload is None:
            self.redis.delete(self.generator_complete_key)
            return

        self.redis.set(self.generator_complete_key, payload, ex=self.FENCE_TTL)

    def generate_tasks(
        self,
        documents_to_prune: set[str],
        celery_app: Celery,
        db_session: Session,
        lock: RedisLock | None,
    ) -> int | None:
        """Queues cleanup for the docs to prune, in tasks of
        DOCUMENT_CLEANUP_BATCH_SIZE docs. Returns the docs queued, or None when
        the cc_pair is gone."""
        last_lock_time = time.monotonic()

        cc_pair = get_connector_credential_pair_from_id(
            db_session=db_session,
            cc_pair_id=int(self.id),
        )
        if not cc_pair:
            return None

        doc_ids = sorted(documents_to_prune)
        for start in range(0, len(doc_ids), DOCUMENT_CLEANUP_BATCH_SIZE):
            current_time = time.monotonic()
            if lock and current_time - last_lock_time >= (
                CELERY_GENERIC_BEAT_LOCK_TIMEOUT / 4
            ):
                lock.reacquire()
                last_lock_time = current_time

            # celery's default task id format is "dd32ded3-00aa-4884-8b21-42f8332e7fac"
            # the actual redis key is "celery-task-meta-dd32ded3-00aa-4884-8b21-42f8332e7fac"
            # we prefix the task id so it's easier to keep track of who created the task
            # aka "documentset_1_6dd32ded3-00aa-4884-8b21-42f8332e7fac"
            custom_task_id = f"{self.subtask_prefix}_{uuid4()}"

            # add to the tracking taskset in redis BEFORE creating the celery task.
            self.redis.sadd(self.taskset_key, custom_task_id)
            self.redis.expire(self.taskset_key, self.TASKSET_TTL)

            send_document_cleanup_task(
                celery_app,
                task_id=custom_task_id,
                document_ids=doc_ids[start : start + DOCUMENT_CLEANUP_BATCH_SIZE],
                connector_id=cc_pair.connector_id,
                credential_id=cc_pair.credential_id,
                tenant_id=self.tenant_id,
                prune_cc_pair_id=cc_pair.id,
            )

        return len(doc_ids)

    def reset(self) -> None:
        # One transaction: a fence left without its ACTIVE_FENCES entry blocks
        # the pair's prunes, and validation cannot find it to reset it.
        with self.redis.pipeline() as pipe:
            pipe.srem(OnyxRedisConstants.ACTIVE_FENCES, self.fence_key)
            pipe.delete(
                self.active_key,
                self.generator_progress_key,
                self.generator_complete_key,
                self.generator_failed_key,
                self.failed_docs_key,
                self.taskset_key,
                self.fence_key,
            )
            pipe.execute()

    @staticmethod
    def remove_from_taskset(id: int, task_id: str, r: TenantRedisClient) -> None:
        taskset_key = f"{RedisConnectorPrune.TASKSET_PREFIX}_{id}"
        r.srem(taskset_key, task_id)
        return

    @staticmethod
    def reset_all(r: TenantRedisClient) -> None:
        """Deletes all redis values for all connectors"""
        for key in r.scan_iter(RedisConnectorPrune.ACTIVE_PREFIX + "*"):
            r.delete(key)

        for key in r.scan_iter(RedisConnectorPrune.TASKSET_PREFIX + "*"):
            r.delete(key)

        for key in r.scan_iter(RedisConnectorPrune.GENERATOR_COMPLETE_PREFIX + "*"):
            r.delete(key)

        for key in r.scan_iter(RedisConnectorPrune.GENERATOR_PROGRESS_PREFIX + "*"):
            r.delete(key)

        for key in r.scan_iter(RedisConnectorPrune.FENCE_PREFIX + "*"):
            r.delete(key)

        for key in r.scan_iter(RedisConnectorPrune.FAILURE_BACKOFF_PREFIX + "*"):
            r.delete(key)

        for key in r.scan_iter(RedisConnectorPrune.GENERATOR_FAILED_PREFIX + "*"):
            r.delete(key)

        for key in r.scan_iter(RedisConnectorPrune.FAILED_DOCS_PREFIX + "*"):
            r.delete(key)
