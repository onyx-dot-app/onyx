import threading
from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import func, select
from tenacity import Retrying, retry_if_result, stop_before_delay, wait_fixed

from onyx.background.celery.apps.client import celery_app
from onyx.background.celery.celery_redis import (
    celery_find_task,
    celery_get_broker_client,
)
from onyx.configs.constants import OnyxCeleryQueues, OnyxCeleryTask, OnyxCeleryWorker
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.models import ScheduledTaskRun
from shared_configs.contextvars import get_current_tenant_id
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.mock_llm import (
    MockLLMManager,
    MockLLMScript,
)
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.reset import celery_worker_name, reset_all
from tests.integration.common_utils.test_models import DATestUser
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
        assert celery_find_task(task_id, queue, broker)

        reset_all()

        assert not celery_find_task(task_id, queue, broker)
    finally:
        celery_app.control.add_consumer(
            queue, destination=[worker], reply=True, timeout=10
        )
    assert _consumes(worker, queue)


def test_a_reset_starts_when_the_running_tasks_end(
    admin_user: DATestUser, mock_llm_server: str
) -> None:
    """A task that runs when a reset starts ends in the old database. The reset
    replaces the database after it, so nothing of the task is in the new one."""
    nonce, gate = uuid4().hex, uuid4().hex
    script = MockLLMScript(mock_llm_server, uuid4().hex)
    reset_errors: list[BaseException] = []

    def reset() -> None:
        try:
            reset_all()
        except BaseException as error:
            reset_errors.append(error)

    resetter = threading.Thread(target=reset)
    try:
        MockLLMManager.create(script.api_base, admin_user)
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

        worker = celery_worker_name(OnyxCeleryWorker.SCHEDULED_TASKS)
        queue = OnyxCeleryQueues.SCHEDULED_TASKS
        resetter.start()
        Retrying(
            retry=retry_if_result(bool),
            stop=stop_before_delay(60),
            wait=wait_fixed(0.2),
        )(_consumes, worker, queue)
        # The held run keeps the old database in place.
        assert UserManager.is_admin(admin_user)
    finally:
        script.release_gate(gate)
        if resetter.is_alive():
            resetter.join(timeout=300)
        script.close()

    assert not resetter.is_alive()
    assert not reset_errors, reset_errors
    assert _consumes(worker, queue)
    with get_session_with_current_tenant() as db_session:
        assert (
            db_session.scalar(select(func.count()).select_from(ScheduledTaskRun)) == 0
        )
