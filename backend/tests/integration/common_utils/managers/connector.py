from typing import Any
from uuid import uuid4

import httpx

from onyx.connectors.models import InputType
from onyx.db.enums import AccessType
from onyx.server.documents.models import ConnectorUpdateRequest, DocumentSource
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.test_models import DATestConnector, DATestUser


class ConnectorManager:
    @staticmethod
    def create_raw(
        user_performing_action: DATestUser,
        name: str,
        source: DocumentSource = DocumentSource.FILE,
        input_type: InputType = InputType.LOAD_STATE,
        connector_specific_config: dict[str, Any] | None = None,
        access_type: AccessType = AccessType.PUBLIC,
        groups: list[int] | None = None,
        refresh_freq: int | None = None,
    ) -> httpx.Response:
        """Raw response, so a test can assert a refusal instead of raising."""
        connector_update_request = ConnectorUpdateRequest(
            name=name,
            source=source,
            input_type=input_type,
            connector_specific_config=(
                connector_specific_config
                or (
                    {
                        "file_locations": [],
                        "file_names": [],
                        "zip_metadata_file_id": None,
                    }
                    if source == DocumentSource.FILE
                    else {}
                )
            ),
            access_type=access_type,
            groups=groups or [],
            refresh_freq=refresh_freq,
        )
        return client.post(
            url=f"{API_SERVER_URL}/manage/admin/connector",
            json=connector_update_request.model_dump(),
            headers=user_performing_action.headers,
        )

    @staticmethod
    def create(
        user_performing_action: DATestUser,
        name: str | None = None,
        source: DocumentSource = DocumentSource.FILE,
        input_type: InputType = InputType.LOAD_STATE,
        connector_specific_config: dict[str, Any] | None = None,
        access_type: AccessType = AccessType.PUBLIC,
        groups: list[int] | None = None,
        refresh_freq: int | None = None,
    ) -> DATestConnector:
        name = f"{name}-connector" if name else f"test-connector-{uuid4()}"
        response = ConnectorManager.create_raw(
            user_performing_action=user_performing_action,
            name=name,
            source=source,
            input_type=input_type,
            connector_specific_config=connector_specific_config,
            access_type=access_type,
            groups=groups,
            refresh_freq=refresh_freq,
        )
        response.raise_for_status()

        response_data = response.json()
        return DATestConnector(
            id=response_data.get("id"),
            name=name,
            source=source,
            input_type=input_type,
            connector_specific_config=connector_specific_config or {},
            groups=groups,
            access_type=access_type,
        )

    @staticmethod
    def edit(
        connector: DATestConnector,
        user_performing_action: DATestUser,
    ) -> None:
        response = client.patch(
            url=f"{API_SERVER_URL}/manage/admin/connector/{connector.id}",
            json=connector.model_dump(exclude={"id"}),
            headers=user_performing_action.headers,
        )
        response.raise_for_status()

    @staticmethod
    def delete(
        connector: DATestConnector,
        user_performing_action: DATestUser,
    ) -> None:
        response = client.delete(
            url=f"{API_SERVER_URL}/manage/admin/connector/{connector.id}",
            headers=user_performing_action.headers,
        )
        response.raise_for_status()

    @staticmethod
    def get_all(
        user_performing_action: DATestUser,
    ) -> list[DATestConnector]:
        response = client.get(
            url=f"{API_SERVER_URL}/manage/connector",
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        return [
            DATestConnector(
                id=conn.get("id"),
                name=conn.get("name", ""),
                source=conn.get("source", DocumentSource.FILE),
                input_type=conn.get("input_type", InputType.LOAD_STATE),
                connector_specific_config=conn.get("connector_specific_config", {}),
            )
            for conn in response.json()
        ]

    @staticmethod
    def get(
        connector_id: int,
        user_performing_action: DATestUser,
    ) -> DATestConnector:
        response = client.get(
            url=f"{API_SERVER_URL}/manage/connector/{connector_id}",
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        conn = response.json()
        return DATestConnector(
            id=conn.get("id"),
            name=conn.get("name", ""),
            source=conn.get("source", DocumentSource.FILE),
            input_type=conn.get("input_type", InputType.LOAD_STATE),
            connector_specific_config=conn.get("connector_specific_config", {}),
        )
