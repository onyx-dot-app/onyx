from unittest.mock import MagicMock, patch

from onyx.background.periodic_poller import _build_periodic_tasks
from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR


@patch(
    "onyx.background.celery.tasks.chat_artifact_indexing.tasks.move_chat_files_to_library",
    return_value=0,
)
@patch(
    "onyx.background.celery.tasks.chat_artifact_indexing.tasks.get_session_with_current_tenant"
)
def test_a_deployment_without_celery_moves_chat_files_to_the_library(
    _mock_session: MagicMock, mock_move: MagicMock
) -> None:
    [task] = [t for t in _build_periodic_tasks() if t.name == "library-move"]
    token = CURRENT_TENANT_ID_CONTEXTVAR.set("tenant_1")
    try:
        task.run_fn()
    finally:
        CURRENT_TENANT_ID_CONTEXTVAR.reset(token)
    mock_move.assert_called_once()
