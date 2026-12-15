from typing import Any, Dict, Optional

from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.test_models import DATestSettings, DATestUser


class SettingsManager:
    @staticmethod
    def get_settings(
        user_performing_action: DATestUser,
    ) -> tuple[Dict[str, Any], str]:
        headers = user_performing_action.headers
        headers.pop("Content-Type", None)

        response = client.get(
            f"{API_SERVER_URL}/settings",
            headers=headers,
        )

        if response.is_error:
            return (
                {},
                f"Failed to get settings - {response.json().get('detail', 'Unknown error')}",
            )

        return response.json(), ""

    @staticmethod
    def update_settings(
        settings: DATestSettings,
        user_performing_action: DATestUser,
    ) -> tuple[Dict[str, Any], str]:
        headers = user_performing_action.headers
        headers.pop("Content-Type", None)

        payload = settings.model_dump()
        response = client.patch(
            f"{API_SERVER_URL}/admin/settings",
            json=payload,
            headers=headers,
        )

        if response.is_error:
            return (
                {},
                f"Failed to update settings - {response.json().get('detail', 'Unknown error')}",
            )

        return response.json(), ""

    @staticmethod
    def set_chrome_browser_enabled(
        enabled: bool, user_performing_action: DATestUser
    ) -> None:
        """Set only the admin switch for the user's Chrome as a chat browser."""
        client.patch(
            f"{API_SERVER_URL}/admin/settings",
            json={"chrome_browser_enabled": enabled},
            headers=user_performing_action.headers,
        ).raise_for_status()

    @staticmethod
    def get_setting(
        key: str,
        user_performing_action: DATestUser,
    ) -> Optional[Any]:
        settings, error = SettingsManager.get_settings(user_performing_action)
        if error:
            return None
        return settings.get(key)
