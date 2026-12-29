from unittest.mock import MagicMock, patch

import pytest

from onyx.background.periodic_poller import _build_periodic_tasks
from onyx.configs import app_configs
from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR


@patch(
    "onyx.background.celery.tasks.chat_artifact_indexing.tasks.move_chat_files_to_library",
    return_value=0,
)
@patch(
    "onyx.background.celery.tasks.chat_artifact_indexing.tasks.get_session_with_current_tenant"
)
@pytest.mark.parametrize("enabled", [True, False])
def test_without_celery_the_poller_moves_chat_files_while_the_library_is_on(
    _mock_session: MagicMock,
    mock_move: MagicMock,
    enabled: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(app_configs, "LIBRARY_ENABLED", enabled)
    [task] = [t for t in _build_periodic_tasks() if t.name == "library-move"]
    token = CURRENT_TENANT_ID_CONTEXTVAR.set("tenant_1")
    try:
        task.run_fn()
    finally:
        CURRENT_TENANT_ID_CONTEXTVAR.reset(token)
    assert mock_move.called is enabled
