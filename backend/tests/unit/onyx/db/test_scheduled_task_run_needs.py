from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from onyx.agents.models import RunStatus
from onyx.db.enums import ScheduledTaskErrorClass, ScheduledTaskRunStatus
from onyx.db.scheduled_task import sync_chat_run__no_commit
from onyx.tools.tool_implementations.question.models import ConnectTarget

_MODULE = "onyx.db.scheduled_task"
_LINEAR = ConnectTarget(integration_id=11, name="Linear")
_JIRA = ConnectTarget(integration_id=12, name="Jira")


@pytest.mark.parametrize(
    ("working", "expected"),
    [
        (
            {12},
            {
                "status": ScheduledTaskRunStatus.FAILED,
                "error_class": ScheduledTaskErrorClass.NEEDS_INTEGRATION,
                "missing_integration_ids": [11],
                "error_detail": "Linear",
            },
        ),
        (
            {11, 12},
            {
                "status": ScheduledTaskRunStatus.SUCCEEDED,
                "error_class": None,
                "missing_integration_ids": None,
                "error_detail": None,
            },
        ),
    ],
)
def test_a_run_does_not_need_an_integration_whose_sign_in_works(
    working: set[int], expected: dict[str, Any]
) -> None:
    """A needed card that is open or answered Not now does not count when
    the owner signed in to its integration in another place."""
    run = MagicMock(status=ScheduledTaskRunStatus.RUNNING, chat_session_id=uuid4())
    response = MagicMock(
        response_status=RunStatus.COMPLETE, response_failure=None, message="Done"
    )
    with (
        patch(f"{_MODULE}.get_run", return_value=run),
        patch(f"{_MODULE}.get_run_response", return_value=response),
        patch(f"{_MODULE}._answered_recently", return_value=False),
        patch(f"{_MODULE}.unmet_needs", return_value=[_LINEAR, _JIRA]),
        patch(
            f"{_MODULE}.signed_in",
            side_effect=lambda integration_id, user, _: (
                user is run.task.user and integration_id in working
            ),
        ),
        patch(f"{_MODULE}.mark_run_status") as mark_run_status,
        patch(f"{_MODULE}.notify_run_owner__no_commit"),
        patch(f"{_MODULE}.reported_nothing_new", return_value=False),
    ):
        assert sync_chat_run__no_commit(MagicMock(), run) == expected["status"]

    recorded = mark_run_status.call_args.kwargs
    assert {key: recorded[key] for key in expected} == expected
