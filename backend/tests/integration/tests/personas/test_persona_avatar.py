"""
Tests for the persona avatar endpoint (`GET /persona/{persona_id}/avatar`).

Covers:
1. Round-trip upload + fetch for the persona owner.
2. Cross-user access honoring the persona's own ACL (public readable by
   everyone, private gated to owner/allowed members).
3. 404 responses for personas without a configured avatar or that do not
   exist at all.
4. Uploads that are not allowlisted images are rejected, so the avatar route
   cannot serve active content such as HTML.
"""

import base64
import io
from typing import NamedTuple

import httpx2
import pytest

from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.file_record import get_filerecord_by_file_id
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.test_models import DATestUser

_AVATAR_PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
    "YAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)


class PersonaAvatarSetup(NamedTuple):
    owner: DATestUser
    other_user: DATestUser
    public_persona_id: int
    private_persona_id: int
    no_avatar_persona_id: int


def _upload_persona_avatar(user: DATestUser, declared_type: str = "image/png") -> str:
    """Upload avatar bytes via the admin upload-image endpoint and return
    the storage file_id the frontend would receive."""
    response = client.post(
        f"{API_SERVER_URL}/admin/persona/upload-image",
        files={
            "file": ("avatar.png", io.BytesIO(_AVATAR_PNG_BYTES), declared_type),
        },
        headers={k: v for k, v in user.headers.items() if k.lower() != "content-type"},
    )
    response.raise_for_status()
    return response.json()["file_id"]


def _create_persona_with_avatar(
    *,
    owner: DATestUser,
    name: str,
    is_public: bool,
    uploaded_image_id: str | None,
) -> int:
    """Create a persona with (or without) a configured avatar and return its
    id. Built from a raw payload rather than `PersonaManager` so the avatar
    field flows straight through the API shape under test."""
    payload = {
        "name": name,
        "description": f"{name} description",
        "system_prompt": "",
        "task_prompt": "",
        "document_set_ids": [],
        "tool_ids": [],
        "is_public": is_public,
        "datetime_aware": False,
        "uploaded_image_id": uploaded_image_id,
    }
    response = client.post(
        f"{API_SERVER_URL}/persona",
        json=payload,
        headers=owner.headers,
    )
    response.raise_for_status()
    return response.json()["id"]


@pytest.fixture
def persona_avatar_setup(reset: None) -> PersonaAvatarSetup:  # noqa: ARG001
    """Owner with three personas — public + avatar, private + avatar, and a
    no-avatar control — plus a second authenticated user for cross-user
    access checks."""
    owner: DATestUser = UserManager.create(name="avatar_owner")
    other: DATestUser = UserManager.create(name="avatar_other")

    public_file_id = _upload_persona_avatar(owner)
    public_persona_id = _create_persona_with_avatar(
        owner=owner,
        name="public avatar persona",
        is_public=True,
        uploaded_image_id=public_file_id,
    )

    private_file_id = _upload_persona_avatar(owner)
    private_persona_id = _create_persona_with_avatar(
        owner=owner,
        name="private avatar persona",
        is_public=False,
        uploaded_image_id=private_file_id,
    )

    no_avatar_persona_id = _create_persona_with_avatar(
        owner=owner,
        name="no avatar persona",
        is_public=True,
        uploaded_image_id=None,
    )

    return PersonaAvatarSetup(
        owner=owner,
        other_user=other,
        public_persona_id=public_persona_id,
        private_persona_id=private_persona_id,
        no_avatar_persona_id=no_avatar_persona_id,
    )


def test_persona_owner_can_fetch_their_avatar(
    persona_avatar_setup: PersonaAvatarSetup,
) -> None:
    response = client.get(
        f"{API_SERVER_URL}/persona/{persona_avatar_setup.public_persona_id}/avatar",
        headers=persona_avatar_setup.owner.headers,
    )
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("image/")
    assert response.content == _AVATAR_PNG_BYTES
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["content-security-policy"] == "sandbox"


@pytest.mark.parametrize(
    "filename, content, declared_type",
    [
        ("payload.html", b"<script>alert(1)</script>", "text/html"),
        ("payload.png", b"<script>alert(1)</script>", "image/png"),
        (
            "payload.svg",
            b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
            "image/svg+xml",
        ),
    ],
)
def test_upload_rejects_non_image_content(
    reset: None,  # noqa: ARG001
    filename: str,
    content: bytes,
    declared_type: str,
) -> None:
    user: DATestUser = UserManager.create(name="avatar_uploader")
    response: httpx2.Response = client.post(
        f"{API_SERVER_URL}/admin/persona/upload-image",
        files={"file": (filename, io.BytesIO(content), declared_type)},
        headers={k: v for k, v in user.headers.items() if k.lower() != "content-type"},
    )
    assert response.status_code == 400, response.text


def test_upload_stores_sniffed_type_not_declared_type(
    persona_avatar_setup: PersonaAvatarSetup,
) -> None:
    owner: DATestUser = persona_avatar_setup.owner
    file_id: str = _upload_persona_avatar(owner, declared_type="text/html")
    persona_id: int = _create_persona_with_avatar(
        owner=owner,
        name="mislabeled avatar persona",
        is_public=True,
        uploaded_image_id=file_id,
    )

    avatar: httpx2.Response = client.get(
        f"{API_SERVER_URL}/persona/{persona_id}/avatar",
        headers=persona_avatar_setup.other_user.headers,
    )
    assert avatar.status_code == 200, avatar.text
    assert avatar.headers["content-type"] == "image/png"


def test_legacy_unsafe_avatar_is_served_as_attachment(
    persona_avatar_setup: PersonaAvatarSetup,
) -> None:
    # Avatars uploaded before content sniffing kept the client-declared type.
    owner: DATestUser = persona_avatar_setup.owner
    file_id: str = _upload_persona_avatar(owner)
    with get_session_with_current_tenant() as db_session:
        file_record = get_filerecord_by_file_id(file_id, db_session)
        file_record.file_type = "text/html"
        db_session.commit()
    persona_id: int = _create_persona_with_avatar(
        owner=owner,
        name="legacy avatar persona",
        is_public=True,
        uploaded_image_id=file_id,
    )

    avatar: httpx2.Response = client.get(
        f"{API_SERVER_URL}/persona/{persona_id}/avatar",
        headers=persona_avatar_setup.other_user.headers,
    )
    assert avatar.status_code == 200, avatar.text
    assert avatar.headers["content-type"] == "application/octet-stream"
    assert avatar.headers["content-disposition"] == "attachment"
    assert avatar.headers["x-content-type-options"] == "nosniff"
    assert avatar.headers["content-security-policy"] == "sandbox"


def test_public_persona_avatar_is_accessible_to_other_users(
    persona_avatar_setup: PersonaAvatarSetup,
) -> None:
    response = client.get(
        f"{API_SERVER_URL}/persona/{persona_avatar_setup.public_persona_id}/avatar",
        headers=persona_avatar_setup.other_user.headers,
    )
    assert response.status_code == 200, response.text
    assert response.content == _AVATAR_PNG_BYTES


def test_private_persona_avatar_is_denied_to_other_users(
    persona_avatar_setup: PersonaAvatarSetup,
) -> None:
    response = client.get(
        f"{API_SERVER_URL}/persona/{persona_avatar_setup.private_persona_id}/avatar",
        headers=persona_avatar_setup.other_user.headers,
    )
    assert response.status_code == 404, (
        f"Non-member should not be able to read a private persona's avatar, "
        f"got {response.status_code}: {response.text}"
    )
    assert response.content != _AVATAR_PNG_BYTES


def test_persona_avatar_returns_404_when_no_avatar_configured(
    persona_avatar_setup: PersonaAvatarSetup,
) -> None:
    response = client.get(
        f"{API_SERVER_URL}/persona/{persona_avatar_setup.no_avatar_persona_id}/avatar",
        headers=persona_avatar_setup.owner.headers,
    )
    assert response.status_code == 404, response.text


def test_persona_avatar_returns_404_for_missing_persona(
    reset: None,  # noqa: ARG001
) -> None:
    user: DATestUser = UserManager.create(name="missing_persona_user")
    response = client.get(
        f"{API_SERVER_URL}/persona/99999999/avatar",
        headers=user.headers,
    )
    assert response.status_code == 404, response.text


def _patch_avatar(
    user: DATestUser, persona_id: int, body: dict[str, str | None]
) -> httpx2.Response:
    return client.patch(
        f"{API_SERVER_URL}/persona/{persona_id}/avatar",
        json=body,
        headers=user.headers,
    )


def test_avatar_patch_changes_only_the_avatar(
    persona_avatar_setup: PersonaAvatarSetup,
) -> None:
    owner = persona_avatar_setup.owner
    persona_id = persona_avatar_setup.public_persona_id
    before = client.get(
        f"{API_SERVER_URL}/persona/{persona_id}", headers=owner.headers
    ).json()

    response = _patch_avatar(owner, persona_id, {"icon_name": "Info"})
    assert response.status_code == 200, response.text

    after = client.get(
        f"{API_SERVER_URL}/persona/{persona_id}", headers=owner.headers
    ).json()
    assert after["icon_name"] == "Info"
    assert after["uploaded_image_id"] is None
    for field in ("name", "description", "system_prompt", "tools", "is_public"):
        assert after[field] == before[field], field


def test_avatar_patch_needs_edit_access(
    persona_avatar_setup: PersonaAvatarSetup,
) -> None:
    response = _patch_avatar(
        persona_avatar_setup.other_user,
        persona_avatar_setup.public_persona_id,
        {"icon_name": "Info"},
    )
    assert response.status_code in (403, 404), response.text


def test_avatar_patch_refuses_an_image_and_an_icon(
    persona_avatar_setup: PersonaAvatarSetup,
) -> None:
    response = _patch_avatar(
        persona_avatar_setup.owner,
        persona_avatar_setup.public_persona_id,
        {"uploaded_image_id": "file-1", "icon_name": "Info"},
    )
    assert response.status_code == 400, response.text
