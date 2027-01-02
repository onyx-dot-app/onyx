from onyx.background.celery.tasks.beat_schedule import BEAT_EXPIRES_DEFAULT
from onyx.background.celery.versioned_apps.client import app as client_app
from onyx.configs.constants import OnyxCeleryPriority, OnyxCeleryTask
from onyx.utils.logger import setup_logger

logger = setup_logger()


def send_connector_deletion_check(tenant_id: str) -> None:
    """Wakes the connector deletion beat. The beat also runs on its own
    schedule, so a failed send only logs."""
    try:
        client_app.send_task(
            OnyxCeleryTask.CHECK_FOR_CONNECTOR_DELETION,
            priority=OnyxCeleryPriority.HIGH,
            kwargs={"tenant_id": tenant_id},
            expires=BEAT_EXPIRES_DEFAULT,
        )
    except Exception:
        logger.exception("Could not send the connector deletion check")
