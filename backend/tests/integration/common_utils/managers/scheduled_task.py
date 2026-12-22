import time
from typing import Any
from uuid import uuid4

from tests.integration.common_utils.constants import API_SERVER_URL, MAX_DELAY
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.test_models import DATestUser

_URL = f"{API_SERVER_URL}/scheduled-tasks"


class ScheduledTaskManager:
    @staticmethod
    def create_paused(prompt: str, user_performing_action: DATestUser) -> str:
        """A paused hourly automation, which runs only when asked to."""
        response = client.post(
            _URL,
            json={
                "name": f"task-{uuid4().hex[:8]}",
                "prompt": prompt,
                "editor_mode": "interval",
                "editor_payload": {"unit": "hours", "every": 1},
                "status": "PAUSED",
                "run_immediately": False,
            },
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        return response.json()["id"]

    @staticmethod
    def delete(task_id: str, user_performing_action: DATestUser) -> None:
        client.delete(
            f"{_URL}/{task_id}", headers=user_performing_action.headers
        ).raise_for_status()

    @staticmethod
    def run_and_wait(
        task_id: str, user_performing_action: DATestUser
    ) -> dict[str, Any]:
        """Start one run and wait until it leaves QUEUED and RUNNING. A run
        that waits for approval also ends the wait."""
        client.post(
            f"{_URL}/{task_id}/run-now", headers=user_performing_action.headers
        ).raise_for_status()
        start = time.monotonic()
        while True:
            response = client.get(
                f"{_URL}/{task_id}/runs", headers=user_performing_action.headers
            )
            response.raise_for_status()
            run = response.json()["items"][0]
            if run["status"] not in ("QUEUED", "RUNNING"):
                return run
            if time.monotonic() - start > MAX_DELAY:
                raise TimeoutError(f"The run did not end within {MAX_DELAY} s: {run}")
            time.sleep(1)  # test-flakes: allow polls the run worker
