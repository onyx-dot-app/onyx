"""The personal-index feature flag. Every personal index route answers 404
while it is off for the caller's tenant."""

from onyx.db.models import User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.feature_flags.factory import get_default_feature_flag_provider
from onyx.feature_flags.feature_flags_keys import PERSONAL_INDEX_FEATURE_FLAG
from onyx.feature_flags.interface import NoOpFeatureFlagProvider
from shared_configs.contextvars import get_current_tenant_id


def personal_index_enabled(user: User) -> bool:
    """Without a flag provider (self-hosted, local development) the feature
    is on, as for the other flags that gate a feature."""
    provider = get_default_feature_flag_provider()
    return isinstance(
        provider, NoOpFeatureFlagProvider
    ) or provider.feature_enabled_for_user_tenant(
        PERSONAL_INDEX_FEATURE_FLAG, user, get_current_tenant_id()
    )


def ensure_personal_index_enabled(user: User) -> None:
    if not personal_index_enabled(user):
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Not found.")
