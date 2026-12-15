from unittest.mock import MagicMock, patch

import pytest
from pydantic import ValidationError

from ee.onyx.server.enterprise_settings.api import admin_ee_put_settings
from ee.onyx.server.enterprise_settings.models import (
    THEME_COLOR_FIELDS,
    EnterpriseSettings,
)
from onyx.error_handling.exceptions import OnyxError
from onyx.server.settings.models import Tier


def test_theme_colors_are_normalized_hex() -> None:
    settings = EnterpriseSettings(
        theme_primary_color="#990000", theme_accent_color="#FFCC00"
    )
    assert settings.theme_primary_color == "#990000"
    assert settings.theme_accent_color == "#ffcc00"
    assert EnterpriseSettings(theme_primary_color="").theme_primary_color is None


@pytest.mark.parametrize(
    "value", ["990000", "#fc0", "red", "#99000g", "#990000;}body{x:y"]
)
def test_theme_colors_reject_non_hex(value: str) -> None:
    with pytest.raises(ValidationError):
        EnterpriseSettings(theme_primary_color=value)


@patch("ee.onyx.server.enterprise_settings.api.store_settings")
@patch(
    "ee.onyx.server.enterprise_settings.api.load_settings",
    return_value=EnterpriseSettings(),
)
@patch("ee.onyx.server.enterprise_settings.api.get_tier", return_value=Tier.BUSINESS)
def test_theme_colors_need_enterprise_tier(
    _get_tier: MagicMock, _load: MagicMock, store: MagicMock
) -> None:
    for field in THEME_COLOR_FIELDS:
        with pytest.raises(OnyxError):
            admin_ee_put_settings(
                EnterpriseSettings.model_validate({field: "#990000"}), MagicMock()
            )
    store.assert_not_called()

    admin_ee_put_settings(EnterpriseSettings(application_name="Trojans"), MagicMock())
    store.assert_called_once()


@patch("ee.onyx.server.enterprise_settings.api.store_settings")
@patch("ee.onyx.server.enterprise_settings.api.get_tier", return_value=Tier.ENTERPRISE)
def test_enterprise_tier_saves_theme_colors(
    _get_tier: MagicMock, store: MagicMock
) -> None:
    settings = EnterpriseSettings(
        theme_primary_color="#990000", theme_accent_color="#ffcc00"
    )
    admin_ee_put_settings(settings, MagicMock())
    store.assert_called_once_with(settings)
