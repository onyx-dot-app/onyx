import threading
import time
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

import pytest
from celery.app.control import Inspect
from sqlalchemy import select
from tenacity import Retrying, retry_if_result, stop_before_delay, wait_fixed

from onyx.background.celery.apps.client import celery_app
from onyx.background.celery.celery_redis import (
    celery_find_task,
    celery_get_broker_client,
)
from onyx.configs.constants import OnyxCeleryQueues, OnyxCeleryTask, OnyxCeleryWorker
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.models import LLMProvider as LLMProviderModel
from shared_configs.contextvars import get_current_tenant_id
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.llm_provider import LLMProviderManager
from tests.integration.common_utils.managers.mock_llm import MockLLMScript
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.reset import celery_worker_name, reset_all
from tests.integration.common_utils.test_models import (
    DATestLLMProvider,
    DATestUser,
)
from tests.integration.mock_services.mock_llm_server.models import (
    Reply,
    RequestConditions,
)


def _consumes(worker: str, queue: str) -> bool:
    replies = celery_app.control.inspect(
        destination=[worker], timeout=10
    ).active_queues()
    return queue in {entry["name"] for entry in (replies or {}).get(worker, [])}


def test_a_reset_deletes_the_tasks_queued_before_it() -> None:
    """A task sent before a reset does not run after it: its arguments name
    rows of the old database."""
    worker = celery_worker_name(OnyxCeleryWorker.HEAVY)
    queue = OnyxCeleryQueues.CSV_GENERATION
    task_id = str(uuid4())
    celery_app.control.cancel_consumer(
        queue, destination=[worker], reply=True, timeout=10
    )
    try:
        now = datetime.now(tz=timezone.utc)
        celery_app.send_task(
            OnyxCeleryTask.EXPORT_QUERY_HISTORY_TASK,
            task_id=task_id,
            queue=queue,
            kwargs={
                "start": now,
                "end": now,
                "start_time": now,
                "tenant_id": get_current_tenant_id(),
            },
        )
        broker = celery_get_broker_client(celery_app)
        # A queue read that started before the cancel can still take the
        # message. The worker has no consumer for it, so it puts it back.
        Retrying(
            retry=retry_if_result(lambda found: not found),
            stop=stop_before_delay(30),
            wait=wait_fixed(0.2),
        )(celery_find_task, task_id, queue, broker)

        reset_all()

        assert not celery_find_task(task_id, queue, broker)
        assert _consumes(worker, queue)
    finally:
        celery_app.control.add_consumer(
            queue, destination=[worker], reply=True, timeout=10
        )


def test_a_reset_ends_after_the_running_tasks_end(
    admin_user: DATestUser, mock_llm_server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A reset does not replace the database while a task of the old one
    runs: the reset ends only after the held task can end."""
    nonce, gate = uuid4().hex, uuid4().hex
    script = MockLLMScript(mock_llm_server, uuid4().hex)
    reset_errors: list[BaseException] = []
    reset_ends: list[float] = []

    # The reset reads the running tasks through Inspect.active. Two reads that
    # show the held run prove that the reset waits for it.
    held_run_seen = threading.Semaphore(0)
    read_active = Inspect.active

    def spy_active(self: Inspect, safe: bool | None = None) -> Any:
        replies = read_active(self, safe)
        if any(
            task["name"] == OnyxCeleryTask.SCHEDULED_TASKS_RUN
            for tasks in (replies or {}).values()
            for task in tasks
        ):
            held_run_seen.release()
        return replies

    monkeypatch.setattr(Inspect, "active", spy_active)

    def reset() -> None:
        try:
            reset_all()
        except BaseException as error:
            reset_errors.append(error)
        finally:
            reset_ends.append(time.monotonic())

    resetter = threading.Thread(target=reset)
    released_at = 0.0
    previous_default = LLMProviderManager.get_default_model(admin_user)
    provider: DATestLLMProvider | None = None
    try:
        provider = LLMProviderManager.create(admin_user, api_base=script.api_base)
        script.conversation(
            nonce,
            Reply(text="Held.", pause_after_first_chunk=gate),
            conditions=RequestConditions(prompt_contains=[nonce]),
        )
        created = client.post(
            f"{API_SERVER_URL}/scheduled-tasks",
            json={
                "name": f"reset-{nonce[:8]}",
                "prompt": f"Answer {nonce}.",
                "editor_mode": "interval",
                "editor_payload": {"unit": "hours", "every": 1},
                "status": "PAUSED",
                "run_immediately": False,
            },
            headers=admin_user.headers,
            cookies=admin_user.cookies,
        )
        created.raise_for_status()
        client.post(
            f"{API_SERVER_URL}/scheduled-tasks/{created.json()['id']}/run-now",
            headers=admin_user.headers,
            cookies=admin_user.cookies,
        ).raise_for_status()
        script.wait_for_requests(
            nonce, 1, timeout=90, failure_message="The run never reached the model"
        )

        resetter.start()
        for _ in range(2):
            assert held_run_seen.acquire(timeout=120), (
                "The reset did not wait for the running task"
            )
        assert resetter.is_alive(), "The reset ended while a task still ran"
        assert UserManager.is_admin(admin_user), "The reset replaced the database"
    finally:
        released_at = time.monotonic()
        script.release_gate(gate)
        if resetter.is_alive():
            resetter.join(timeout=300)
        # A reset that replaced the database removed the provider; its name is
        # unique, so the old row is the provider of this test.
        with get_session_with_current_tenant() as db_session:
            provider_stays = provider is not None and db_session.scalar(
                select(LLMProviderModel.id).where(
                    LLMProviderModel.name == provider.name
                )
            )
        if provider is not None and provider_stays:
            if previous_default is not None:
                LLMProviderManager.set_default(previous_default, admin_user)
            LLMProviderManager.delete(
                provider,
                user_performing_action=admin_user,
                force=previous_default is None,
            )
        script.close()

    assert not resetter.is_alive()
    assert not reset_errors, reset_errors
    assert reset_ends[0] > released_at
    assert _consumes(
        celery_worker_name(OnyxCeleryWorker.SCHEDULED_TASKS),
        OnyxCeleryQueues.SCHEDULED_TASKS,
    )
