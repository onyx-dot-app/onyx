from typing import Any, Dict

from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.test_models import DATestSettings, DATestUser


class SettingsManager:
    @staticmethod
    def get_settings(
        user_performing_action: DATestUser,
    ) -> Dict[str, Any]:
        response = client.get(
            f"{API_SERVER_URL}/settings",
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        return response.json()

    @staticmethod
    def update_settings(
        settings: DATestSettings,
        user_performing_action: DATestUser,
    ) -> Dict[str, Any]:
        response = client.patch(
            f"{API_SERVER_URL}/admin/settings",
            json=settings.model_dump(),
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        return response.json()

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
