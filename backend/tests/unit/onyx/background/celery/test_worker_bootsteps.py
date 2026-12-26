"""Every worker app has the shared bootsteps. A new worker app without them has
no liveness file and leaves its threads idle between tasks."""

import importlib
import pkgutil

import pytest

from onyx.background.celery import versioned_apps
from onyx.background.celery.apps.app_base import BrokerPollTick, LivenessProbe

NOT_WORKERS = {"beat", "client"}
WORKERS = sorted(
    {module.name for module in pkgutil.iter_modules(versioned_apps.__path__)}
    - NOT_WORKERS
)


@pytest.mark.parametrize("worker", WORKERS)
def test_worker_app_has_the_shared_bootsteps(worker: str) -> None:
    app = importlib.import_module(f"onyx.background.celery.apps.{worker}").celery_app

    assert LivenessProbe in app.steps["worker"]
    assert BrokerPollTick in app.steps["consumer"]
