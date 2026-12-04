from io import BytesIO
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from onyx.auth.users import get_anonymous_user, optional_user
from onyx.configs.constants import FileOrigin
from onyx.error_handling.exceptions import OnyxError
from onyx.server.features.persona.api import get_persona_avatar


@pytest.fixture(autouse=True)
def mock_avatar_session():
    with patch("onyx.server.features.persona.api.get_session_with_current_tenant"):
        yield


def test_get_persona_avatar_not_found():
    request = MagicMock()
    request.headers.get.return_value = None

    with patch(
        "onyx.server.features.persona.api.get_persona_by_id",
        side_effect=ValueError("Not found"),
    ):
        with pytest.raises(OnyxError) as exc_info:
            get_persona_avatar(
                persona_id=999,
                request=request,
                user=get_anonymous_user(),
            )
        assert exc_info.value.status_code == 404


def test_get_persona_avatar_private_anonymous_rejected():
    request = MagicMock()
    request.headers.get.return_value = None

    mock_persona = MagicMock()
    mock_persona.is_public = False
    mock_persona.uploaded_image_id = "img-123"

    with patch(
        "onyx.server.features.persona.api.get_persona_by_id", return_value=mock_persona
    ):
        with pytest.raises(OnyxError) as exc_info:
            get_persona_avatar(
                persona_id=1,
                request=request,
                user=get_anonymous_user(),
            )
        assert exc_info.value.status_code == 404


def test_get_persona_avatar_public_anonymous_success():
    request = MagicMock()
    request.headers.get.return_value = None

    mock_persona = MagicMock()
    mock_persona.is_public = True
    mock_persona.uploaded_image_id = "img-123"

    mock_file_record = MagicMock()
    mock_file_record.file_origin = FileOrigin.CHAT_UPLOAD
    mock_file_record.file_type = "image/png"

    mock_file_store = MagicMock()
    mock_file_store.read_file.return_value = BytesIO(b"png-data")

    with (
        patch(
            "onyx.server.features.persona.api.get_persona_by_id",
            return_value=mock_persona,
        ),
        patch(
            "onyx.server.features.persona.api.get_filerecord_by_file_id_optional",
            return_value=mock_file_record,
        ),
        patch(
            "onyx.server.features.persona.api.get_default_file_store",
            return_value=mock_file_store,
        ),
    ):
        response = get_persona_avatar(
            persona_id=1,
            request=request,
            user=get_anonymous_user(),
        )
        assert response.status_code == 200
        assert response.media_type == "image/png"
        assert response.headers["vary"] == "Cookie, Authorization"


def test_get_persona_avatar_anonymous_rejected_when_disabled():
    app = FastAPI()
    app.get("/{persona_id}/avatar")(get_persona_avatar)
    app.dependency_overrides[optional_user] = lambda: None

    with (
        patch("onyx.auth.users.anonymous_user_enabled", return_value=False),
        patch("onyx.auth.users.get_current_tenant_id", return_value="public"),
        TestClient(app) as client,
    ):
        response = client.get("/1/avatar")

    assert response.status_code == 403
