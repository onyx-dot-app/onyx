from unittest.mock import MagicMock, patch

import pytest
from pydantic import ValidationError

from ee.onyx.server.enterprise_settings.api import admin_ee_put_settings
from ee.onyx.server.enterprise_settings.models import EnterpriseSettings
from onyx.error_handling.exceptions import OnyxError
from onyx.server.settings.models import THEME_FIELDS, Tier


def test_theme_colors_are_normalized_hex() -> None:
    settings = EnterpriseSettings(
        theme_base_color="#FFF8EE", theme_accent_color="#990000"
    )
    assert settings.theme_base_color == "#fff8ee"
    assert settings.theme_accent_color == "#990000"
    assert EnterpriseSettings(theme_base_color="").theme_base_color is None


@pytest.mark.parametrize(
    "value", ["990000", "#fc0", "red", "#99000g", "#990000;}body{x:y"]
)
def test_theme_colors_reject_non_hex(value: str) -> None:
    with pytest.raises(ValidationError):
        EnterpriseSettings(theme_accent_color=value)


@pytest.mark.parametrize("value", [-1, 101])
def test_theme_contrast_stays_in_range(value: int) -> None:
    with pytest.raises(ValidationError):
        EnterpriseSettings(theme_contrast=value)


@patch("ee.onyx.server.enterprise_settings.api.store_settings")
@patch(
    "ee.onyx.server.enterprise_settings.api.load_settings",
    return_value=EnterpriseSettings(),
)
@patch("ee.onyx.server.enterprise_settings.api.get_tier", return_value=Tier.COMMUNITY)
def test_theme_settings_need_enterprise_tier(
    _get_tier: MagicMock, _load: MagicMock, store: MagicMock
) -> None:
    for field in THEME_FIELDS:
        value = 50 if field == "theme_contrast" else "#990000"
        with pytest.raises(OnyxError):
            admin_ee_put_settings(
                EnterpriseSettings.model_validate({field: value}), MagicMock()
            )
    with pytest.raises(OnyxError):
        admin_ee_put_settings(
            EnterpriseSettings(allow_user_theme_colors=True), MagicMock()
        )
    store.assert_not_called()

    admin_ee_put_settings(EnterpriseSettings(application_name="Trojans"), MagicMock())
    store.assert_called_once()


@patch("ee.onyx.server.enterprise_settings.api.store_settings")
@patch("ee.onyx.server.enterprise_settings.api.get_tier", return_value=Tier.ENTERPRISE)
def test_enterprise_tier_saves_theme_settings(
    _get_tier: MagicMock, store: MagicMock
) -> None:
    settings = EnterpriseSettings(
        theme_base_color="#fff8ee", theme_accent_color="#990000", theme_contrast=60
    )
    admin_ee_put_settings(settings, MagicMock())
    store.assert_called_once_with(settings)
