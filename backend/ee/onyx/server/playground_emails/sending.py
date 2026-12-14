"""Sends playground emails while they are turned on."""

import asyncio

from onyx.configs.app_configs import EMAIL_CONFIGURED, PLAYGROUND_EMAILS_ENABLED
from onyx.server.features.lifecycle_emails.definitions import EmailDefinition
from onyx.server.features.lifecycle_emails.sender import send_lifecycle_email
from onyx.utils.logger import setup_logger
from shared_configs.configs import IS_PLAYGROUND

logger = setup_logger()

PLAYGROUND_EMAILS_ON = IS_PLAYGROUND and PLAYGROUND_EMAILS_ENABLED and EMAIL_CONFIGURED


async def send_quietly(user_email: str, email: EmailDefinition) -> None:
    """Sends a playground email from a request. A failed send is logged and
    never fails the request."""
    if not PLAYGROUND_EMAILS_ON:
        return
    try:
        await asyncio.to_thread(send_lifecycle_email, user_email, email)
    except Exception:
        logger.exception("Playground email failed: %s", email.key)
