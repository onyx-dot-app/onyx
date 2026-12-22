from unittest.mock import MagicMock, patch

import pytest

from ee.onyx.server.personal_index.flag import ensure_personal_index_enabled
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.feature_flags.feature_flags_keys import PERSONAL_INDEX_FEATURE_FLAG
from onyx.feature_flags.interface import NoOpFeatureFlagProvider

_MODULE = "ee.onyx.server.personal_index.flag"


def test_on_without_a_flag_provider() -> None:
    with patch(
        f"{_MODULE}.get_default_feature_flag_provider",
        return_value=NoOpFeatureFlagProvider(),
    ):
        ensure_personal_index_enabled(MagicMock())


@pytest.mark.parametrize("enabled", [True, False])
def test_follows_the_flag(enabled: bool) -> None:
    provider = MagicMock()
    provider.feature_enabled_for_user_tenant.return_value = enabled
    user = MagicMock()
    with (
        patch(f"{_MODULE}.get_default_feature_flag_provider", return_value=provider),
        patch(f"{_MODULE}.get_current_tenant_id", return_value="tenant_x"),
    ):
        if enabled:
            ensure_personal_index_enabled(user)
        else:
            with pytest.raises(OnyxError) as exc:
                ensure_personal_index_enabled(user)
            assert exc.value.error_code == OnyxErrorCode.NOT_FOUND
    provider.feature_enabled_for_user_tenant.assert_called_once_with(
        PERSONAL_INDEX_FEATURE_FLAG, user, "tenant_x"
    )
