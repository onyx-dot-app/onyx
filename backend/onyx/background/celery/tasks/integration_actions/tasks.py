from celery import shared_task

from onyx.configs.constants import OnyxCeleryTask
from onyx.integrations.kinds.api import write_unwritten_api_actions


@shared_task(
    name=OnyxCeleryTask.CHECK_FOR_UNWRITTEN_API_ACTIONS, ignore_result=True, trail=False
)
def check_for_unwritten_api_actions(*, tenant_id: str) -> None:  # noqa: ARG001
    """Write the actions of each API integration that has none yet. The
    missing rows are the state, so a run that finds none does nothing."""
    write_unwritten_api_actions()
