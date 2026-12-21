from unittest.mock import MagicMock, patch

import pytest

from onyx.db.models import UserPreferences
from onyx.error_handling.exceptions import OnyxError
from onyx.server.manage.users import (
    effective_theme_colors,
    update_user_theme_colors_api,
)
from onyx.server.settings.models import THEME_FIELDS, ThemeColors, Tier

_USERS = "onyx.server.manage.users"


def _call(body: ThemeColors) -> None:
    update_user_theme_colors_api(
        body, MagicMock(), MagicMock(), MagicMock(), MagicMock()
    )


@patch(f"{_USERS}.set_appearance_cookie")
@patch(f"{_USERS}.upsert_user_preferences__no_commit")
@patch(f"{_USERS}.fetch_user_preferences", return_value=UserPreferences())
@patch(f"{_USERS}.get_current_tier", return_value=Tier.BUSINESS)
def test_user_theme_colors_need_enterprise_tier(
    _tier: MagicMock, _fetch: MagicMock, upsert: MagicMock, _cookie: MagicMock
) -> None:
    for field in THEME_FIELDS:
        value = 50 if field == "theme_contrast" else "#990000"
        with pytest.raises(OnyxError):
            _call(ThemeColors.model_validate({field: value}))
    upsert.assert_not_called()

    # Saving the values already saved changes nothing, so any tier may.
    _call(ThemeColors())
    upsert.assert_called_once()


@patch(f"{_USERS}.set_appearance_cookie")
@patch(f"{_USERS}.upsert_user_preferences__no_commit")
@patch(f"{_USERS}.fetch_user_preferences", return_value=UserPreferences())
@patch(f"{_USERS}.get_current_tier", return_value=Tier.ENTERPRISE)
@patch(f"{_USERS}.user_theme_colors_allowed", return_value=False)
def test_user_theme_colors_need_the_admin_setting(
    _allowed: MagicMock,
    _tier: MagicMock,
    _fetch: MagicMock,
    upsert: MagicMock,
    _cookie: MagicMock,
) -> None:
    with pytest.raises(OnyxError):
        _call(ThemeColors(theme_base_color="#990000"))
    upsert.assert_not_called()

    # Saving the values already saved changes nothing, so it is allowed.
    _call(ThemeColors())
    upsert.assert_called_once()


@patch(f"{_USERS}.set_appearance_cookie")
@patch(f"{_USERS}.upsert_user_preferences__no_commit")
@patch(f"{_USERS}.fetch_user_preferences", return_value=UserPreferences())
@patch(f"{_USERS}.get_current_tier", return_value=Tier.ENTERPRISE)
@patch(f"{_USERS}.user_theme_colors_allowed", return_value=True)
def test_enterprise_tier_saves_user_theme_colors(
    _allowed: MagicMock,
    _tier: MagicMock,
    _fetch: MagicMock,
    upsert: MagicMock,
    cookie: MagicMock,
) -> None:
    _call(ThemeColors(theme_base_color="#FFF8EE", theme_contrast=40))
    assert upsert.call_args.kwargs == {
        "theme_base_color": "#fff8ee",
        "theme_accent_color": None,
        "theme_contrast": 40,
    }
    cookie.assert_called_once()


@pytest.mark.parametrize(
    ("tier", "allowed", "applies"),
    [
        (Tier.COMMUNITY, True, False),
        (Tier.BUSINESS, True, False),
        (Tier.ENTERPRISE, False, False),
        (Tier.ENTERPRISE, True, True),
    ],
)
def test_saved_user_theme_colors_apply_only_when_allowed_on_enterprise(
    tier: Tier, allowed: bool, applies: bool
) -> None:
    saved = UserPreferences(theme_base_color="#fdf8ee", theme_contrast=40)
    with (
        patch(f"{_USERS}.get_current_tier", return_value=tier),
        patch(f"{_USERS}.user_theme_colors_allowed", return_value=allowed),
    ):
        colors = effective_theme_colors(saved)
    expected = ThemeColors(theme_base_color="#fdf8ee", theme_contrast=40)
    assert colors == (expected if applies else ThemeColors())
