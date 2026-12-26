from typing import cast

from celery import Celery
from redis.lock import Lock as RedisLock
from sqlalchemy.orm import Session

from onyx.configs.constants import OnyxCeleryPriority, OnyxRedisConstants
from onyx.db.document import stream_document_ids
from onyx.redis.redis_metadata_sync import send_metadata_sync_tasks
from onyx.redis.redis_object_helper import RedisObjectHelper
from onyx.redis.tenant_redis_client import TenantRedisClient
from onyx.utils.variable_functionality import (
    fetch_versioned_implementation,
    global_version,
)


class RedisUserGroup(RedisObjectHelper):
    PREFIX = "usergroup"
    FENCE_PREFIX = PREFIX + "_fence"
    FENCE_TTL = 7 * 24 * 60 * 60  # 7 days - defensive TTL to prevent memory leaks
    TASKSET_PREFIX = PREFIX + "_taskset"
    TASKSET_TTL = FENCE_TTL

    def __init__(self, tenant_id: str, id: int) -> None:
        super().__init__(tenant_id, str(id))

    @property
    def fenced(self) -> bool:
        if self.redis.exists(self.fence_key):
            return True

        return False

    def set_fence(self, payload: int | None) -> None:
        if payload is None:
            self.redis.srem(OnyxRedisConstants.ACTIVE_FENCES, self.fence_key)
            self.redis.delete(self.fence_key)
            return

        self.redis.set(self.fence_key, payload, ex=self.FENCE_TTL)
        self.redis.sadd(OnyxRedisConstants.ACTIVE_FENCES, self.fence_key)

    @property
    def payload(self) -> int | None:
        bytes = self.redis.get(self.fence_key)
        if bytes is None:
            return None

        progress = int(cast(int, bytes))
        return progress

    def generate_tasks(
        self,
        max_tasks: int,  # noqa: ARG002
        celery_app: Celery,
        db_session: Session,
        redis_client: TenantRedisClient,
        lock: RedisLock,
        tenant_id: str,
    ) -> int | None:
        """Max tasks is ignored for now until we can build the logic to mark the
        user group up to date over multiple batches.
        """
        if not global_version.is_ee_version():
            return 0

        try:
            construct_document_id_select_by_usergroup = fetch_versioned_implementation(
                "onyx.db.user_group",
                "construct_document_id_select_by_usergroup",
            )
        except ModuleNotFoundError:
            return 0

        stmt = construct_document_id_select_by_usergroup(int(self._id))
        num_docs = send_metadata_sync_tasks(
            db_session=db_session,
            # Read at once, about 6 MB for 50,000 ids. A page by id costs as much
            # as the whole statement, because the DISTINCT runs over all links.
            document_ids=list(stream_document_ids(db_session, stmt)),
            celery_app=celery_app,
            redis_client=redis_client,
            lock=lock,
            tenant_id=tenant_id,
            task_id_prefix=self.task_id_prefix,
            taskset_key=self.taskset_key,
            taskset_ttl=self.TASKSET_TTL,
            priority=OnyxCeleryPriority.MEDIUM,
            # on_task_revoked removes an expired task from the taskset, so the
            # group would be marked synced with these documents not synced. The
            # fence allows one task per document at a time.
            expires=None,
            mark_modified=True,
        )
        return num_docs

    def reset(self) -> None:
        self.redis.srem(OnyxRedisConstants.ACTIVE_FENCES, self.fence_key)
        self.redis.delete(self.taskset_key)
        self.redis.delete(self.fence_key)

    @staticmethod
    def reset_all(r: TenantRedisClient) -> None:
        for key in r.scan_iter(RedisUserGroup.TASKSET_PREFIX + "*"):
            r.delete(key)

        for key in r.scan_iter(RedisUserGroup.FENCE_PREFIX + "*"):
            r.delete(key)
