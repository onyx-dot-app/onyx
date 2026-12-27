"""What `/settings` reports about the playground trial: when it ends, when the
tenant's data is deleted after it, and how an admin reaches sales. Each sales
choice is offered only when the deployment sets it up."""

from onyx.configs.app_configs import EMAIL_CONFIGURED
from onyx.server.models import TrialDates
from onyx.server.usage_limits import tenant_trial_dates_fn
from shared_configs.configs import (
    IS_PLAYGROUND,
    PLAYGROUND_SALES_CAL_LINK,
    PLAYGROUND_SALES_EMAIL,
)
from shared_configs.contextvars import get_current_tenant_id


def trial_dates() -> TrialDates:
    """When the tenant's trial ends and when its data is deleted, from the
    control plane's per-tenant feed, which follows sales extensions. Unknown
    off the playground or while the control plane cannot be read."""
    if not IS_PLAYGROUND:
        return TrialDates()
    return tenant_trial_dates_fn(get_current_tenant_id())


# The cal.com booking link, or None when calls are not offered.
SALES_CAL_LINK: str | None = (
    PLAYGROUND_SALES_CAL_LINK if IS_PLAYGROUND and PLAYGROUND_SALES_CAL_LINK else None
)

# Whether a lead can be emailed to sales: an address and a mail sender.
SALES_EMAIL_ENABLED: bool = (
    IS_PLAYGROUND and bool(PLAYGROUND_SALES_EMAIL) and EMAIL_CONFIGURED
)
