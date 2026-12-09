"""What `/settings` reports about the playground trial: when it ends, and how
an admin reaches sales. Each sales choice is offered only when the deployment
sets it up."""

from datetime import datetime

from onyx.configs.app_configs import EMAIL_CONFIGURED
from onyx.server.usage_limits import tenant_trial_end_fn
from shared_configs.configs import (
    IS_PLAYGROUND,
    PLAYGROUND_SALES_CAL_LINK,
    PLAYGROUND_SALES_EMAIL,
)
from shared_configs.contextvars import get_current_tenant_id


def trial_end() -> datetime | None:
    """When the tenant's trial ends, from the control plane's per-tenant feed,
    which follows sales extensions. None off the playground or while the
    control plane cannot be read."""
    return tenant_trial_end_fn(get_current_tenant_id()) if IS_PLAYGROUND else None


def sales_cal_link() -> str | None:
    """The cal.com booking link, or None when calls are not offered."""
    return (
        PLAYGROUND_SALES_CAL_LINK
        if IS_PLAYGROUND and PLAYGROUND_SALES_CAL_LINK
        else None
    )


def sales_email_enabled() -> bool:
    """Whether a lead can be emailed to sales: an address and a mail sender."""
    return IS_PLAYGROUND and bool(PLAYGROUND_SALES_EMAIL) and EMAIL_CONFIGURED
