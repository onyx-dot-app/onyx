import io
import zipfile
from collections.abc import Sequence
from typing import Literal, TypeVar
from uuid import UUID, uuid4

import httpx2
from pydantic import BaseModel

from onyx.db.enums import PluginPublishingPolicy, SkillSharePermission
from onyx.server.features.skill.models import (
    PluginUploadPreview,
    PluginUploadResponse,
    SkillCreateRequest,
    SkillEditableDetailResponse,
    SkillGroupShareRequest,
    SkillPatchRequest,
    SkillPreviewResponse,
    SkillPublishRequest,
    SkillResponse,
    SkillReviewRequestResponse,
    SkillShareRequest,
    SkillsList,
    SkillUserShareRequest,
    SkillVersionPreviewResponse,
    SkillVersionResponse,
    SkillVersionRestoreRequest,
    TransferSkillOwnershipRequest,
)
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.test_models import DATestUser

_ResponseModel = TypeVar("_ResponseModel", bound=BaseModel)


def _response_model(
    response: httpx2.Response,
    model: type[_ResponseModel],
) -> _ResponseModel:
    return model.model_validate(response.json())


def build_minimal_bundle(
    name: str,
    *,
    description: str | None = None,
) -> bytes:
    """Build a minimal valid skill bundle zip with SKILL.md.

    ``name`` and ``description`` are written into the bundle's frontmatter,
    which is the canonical metadata source.
    """
    description = description or f"Description for {name}"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "SKILL.md",
            f"---\nname: {name}\ndescription: {description}\n---\n\nSkill instructions.",
        )
    return buf.getvalue()


class SkillManager:
    @staticmethod
    def _post_plugin_zip(
        user_performing_action: DATestUser, route: str, bundle_bytes: bytes
    ) -> httpx2.Response:
        headers = dict(user_performing_action.headers)
        headers.pop("Content-Type", None)
        response = client.post(
            f"{API_SERVER_URL}/plugins/{route}",
            files={
                "bundle": ("plugin.zip", io.BytesIO(bundle_bytes), "application/zip")
            },
            headers=headers,
        )
        response.raise_for_status()
        return response

    @staticmethod
    def inspect_plugin_upload(
        user_performing_action: DATestUser, bundle_bytes: bytes
    ) -> PluginUploadPreview:
        return _response_model(
            SkillManager._post_plugin_zip(
                user_performing_action, "upload/inspect", bundle_bytes
            ),
            PluginUploadPreview,
        )

    @staticmethod
    def upload_plugin(
        user_performing_action: DATestUser, bundle_bytes: bytes
    ) -> PluginUploadResponse:
        return _response_model(
            SkillManager._post_plugin_zip(
                user_performing_action, "upload", bundle_bytes
            ),
            PluginUploadResponse,
        )

    @staticmethod
    def set_publishing(
        policy: PluginPublishingPolicy, user_performing_action: DATestUser
    ) -> None:
        response = client.patch(
            f"{API_SERVER_URL}/admin/settings",
            json={"plugin_publishing": policy.value},
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        assert response.json()["plugin_publishing"] == policy.value

    @staticmethod
    def list_versions(
        skill_id: UUID,
        user_performing_action: DATestUser,
    ) -> list[SkillVersionResponse]:
        response = client.get(
            f"{API_SERVER_URL}/plugins/{skill_id}/versions",
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        return [SkillVersionResponse.model_validate(item) for item in response.json()]

    @staticmethod
    def preview_version(
        skill_id: UUID, version_id: UUID, user_performing_action: DATestUser
    ) -> SkillVersionPreviewResponse:
        response = client.get(
            f"{API_SERVER_URL}/plugins/{skill_id}/versions/{version_id}",
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        return _response_model(response, SkillVersionPreviewResponse)

    @staticmethod
    def version_get(
        skill_id: UUID,
        version_id: UUID,
        route: str,
        user_performing_action: DATestUser,
        params: dict[str, str] | None = None,
    ) -> httpx2.Response:
        """GET `/plugins/{id}/versions/{version_id}/{route}`."""
        return client.get(
            f"{API_SERVER_URL}/plugins/{skill_id}/versions/{version_id}/{route}",
            params=params,
            headers=user_performing_action.headers,
        )

    @staticmethod
    def download_version(
        skill_id: UUID, version_id: UUID, user_performing_action: DATestUser
    ) -> zipfile.ZipFile:
        response = client.get(
            f"{API_SERVER_URL}/plugins/{skill_id}/versions/{version_id}/bundle",
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        assert response.headers["content-type"] == "application/zip"
        return zipfile.ZipFile(io.BytesIO(response.content))

    @staticmethod
    def restore_version_response(
        skill_id: UUID,
        version_id: UUID,
        base_version_id: UUID,
        user_performing_action: DATestUser,
    ) -> httpx2.Response:
        return client.post(
            f"{API_SERVER_URL}/plugins/{skill_id}/versions/{version_id}/restore",
            json=SkillVersionRestoreRequest(base_version_id=base_version_id).model_dump(
                mode="json"
            ),
            headers=user_performing_action.headers,
        )

    @staticmethod
    def restore_version(
        skill_id: UUID,
        version_id: UUID,
        base_version_id: UUID,
        user_performing_action: DATestUser,
    ) -> SkillEditableDetailResponse:
        response = SkillManager.restore_version_response(
            skill_id, version_id, base_version_id, user_performing_action
        )
        response.raise_for_status()
        return _response_model(response, SkillEditableDetailResponse)

    @staticmethod
    def publish_response(
        skill_id: UUID,
        user_performing_action: DATestUser,
        base_version_id: UUID | None = None,
    ) -> httpx2.Response:
        return client.post(
            f"{API_SERVER_URL}/plugins/{skill_id}/publish",
            json=SkillPublishRequest(base_version_id=base_version_id).model_dump(
                mode="json"
            ),
            headers=user_performing_action.headers,
        )

    @staticmethod
    def publish(
        skill_id: UUID,
        user_performing_action: DATestUser,
        base_version_id: UUID | None = None,
    ) -> SkillResponse:
        response = SkillManager.publish_response(
            skill_id, user_performing_action, base_version_id
        )
        response.raise_for_status()
        return _response_model(response, SkillResponse)

    @staticmethod
    def review_response(
        skill_id: UUID,
        version_id: UUID,
        decision: Literal["approve", "deny"],
        user_performing_action: DATestUser,
        reason: str | None = None,
    ) -> httpx2.Response:
        return client.post(
            f"{API_SERVER_URL}/plugins/{skill_id}/versions/{version_id}/{decision}",
            json={"reason": reason} if reason is not None else None,
            headers=user_performing_action.headers,
        )

    @staticmethod
    def review(
        skill_id: UUID,
        version_id: UUID,
        decision: Literal["approve", "deny"],
        user_performing_action: DATestUser,
        reason: str | None = None,
    ) -> SkillResponse:
        response = SkillManager.review_response(
            skill_id, version_id, decision, user_performing_action, reason
        )
        response.raise_for_status()
        return _response_model(response, SkillResponse)

    @staticmethod
    def list_review_requests(
        user_performing_action: DATestUser,
    ) -> list[SkillReviewRequestResponse]:
        response = client.get(
            f"{API_SERVER_URL}/plugins/review-requests",
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        return [
            SkillReviewRequestResponse.model_validate(item) for item in response.json()
        ]

    @staticmethod
    def create_from_editor(
        user_performing_action: DATestUser,
        *,
        name: str,
        description: str,
        instructions_markdown: str,
        upload_bytes: bytes | None = None,
        upload_filename: str = "supporting-file.txt",
        auto_enable: bool = True,
    ) -> SkillResponse:
        create_request = SkillCreateRequest(
            name=name,
            description=description,
            instructions_markdown=instructions_markdown,
        )
        headers = dict(user_performing_action.headers)
        headers.pop("Content-Type", None)
        form_fields = create_request.model_dump(mode="json")
        files: dict[str, tuple[str | None, object, str | None]] = {
            field: (None, value, None) for field, value in form_fields.items()
        }
        files["auto_enable"] = (None, str(auto_enable).lower(), None)
        if upload_bytes is not None:
            files["upload"] = (
                upload_filename,
                io.BytesIO(upload_bytes),
                "application/octet-stream",
            )
        response = client.post(
            f"{API_SERVER_URL}/plugins/editor",
            files=files,
            headers=headers,
        )
        response.raise_for_status()
        return _response_model(response, SkillResponse)

    @staticmethod
    def create_custom(
        user_performing_action: DATestUser,
        *,
        name: str | None = None,
        description: str | None = None,
        is_public: bool = False,
        group_ids: list[int] | None = None,
        bundle_bytes: bytes | None = None,
        filename: str | None = None,
        auto_enable: bool = True,
    ) -> SkillResponse:
        name = name or f"test-skill-{uuid4().hex[:8]}"
        if bundle_bytes is None:
            bundle_bytes = build_minimal_bundle(name, description=description)

        headers = dict(user_performing_action.headers)
        headers.pop("Content-Type", None)

        response = client.post(
            f"{API_SERVER_URL}/plugins/skill-bundle",
            files={
                "auto_enable": (None, str(auto_enable).lower(), None),
                "bundle": (
                    filename or f"{name}.zip",
                    io.BytesIO(bundle_bytes),
                    "application/zip",
                ),
            },
            headers=headers,
        )
        response.raise_for_status()
        skill = _response_model(response, SkillResponse)

        if is_public or group_ids:
            share_req = SkillShareRequest(
                public_permission=SkillSharePermission.VIEWER if is_public else None,
                group_shares=[
                    SkillGroupShareRequest(
                        group_id=group_id,
                        permission=SkillSharePermission.VIEWER,
                    )
                    for group_id in group_ids or []
                ],
            )
            share_response = client.patch(
                f"{API_SERVER_URL}/plugins/{skill.id}/share",
                json=share_req.model_dump(mode="json", exclude_unset=True),
                headers=user_performing_action.headers,
            )
            share_response.raise_for_status()
            return _response_model(share_response, SkillResponse)

        return skill

    @staticmethod
    def patch_custom(
        skill: SkillResponse,
        user_performing_action: DATestUser,
        patch_req: SkillPatchRequest,
    ) -> SkillResponse:
        response = client.patch(
            f"{API_SERVER_URL}/plugins/{skill.id}",
            json=patch_req.model_dump(
                mode="json",
                exclude_unset=True,
            ),
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        return _response_model(response, SkillResponse)

    @staticmethod
    def replace_bundle(
        skill: SkillResponse,
        bundle_bytes: bytes,
        user_performing_action: DATestUser,
    ) -> SkillResponse:
        headers = dict(user_performing_action.headers)
        headers.pop("Content-Type", None)

        response = client.put(
            f"{API_SERVER_URL}/plugins/{skill.id}/bundle",
            files={
                "bundle": (
                    f"{skill.name}.zip",
                    io.BytesIO(bundle_bytes),
                    "application/zip",
                )
            },
            headers=headers,
        )
        response.raise_for_status()
        return _response_model(response, SkillResponse)

    @staticmethod
    def upload_files(
        skill: SkillResponse,
        upload_bytes: bytes,
        filename: str,
        user_performing_action: DATestUser,
    ) -> SkillEditableDetailResponse:
        headers = dict(user_performing_action.headers)
        headers.pop("Content-Type", None)

        response = client.post(
            f"{API_SERVER_URL}/plugins/{skill.id}/files",
            files={
                "upload": (
                    filename,
                    io.BytesIO(upload_bytes),
                    "application/octet-stream",
                )
            },
            headers=headers,
        )
        response.raise_for_status()
        return _response_model(response, SkillEditableDetailResponse)

    @staticmethod
    def remove_file(
        skill: SkillResponse,
        path: str,
        user_performing_action: DATestUser,
    ) -> SkillEditableDetailResponse:
        response = client.delete(
            f"{API_SERVER_URL}/plugins/{skill.id}/files",
            params={"path": path},
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        return _response_model(response, SkillEditableDetailResponse)

    @staticmethod
    def replace_group_shares(
        skill: SkillResponse,
        group_ids: list[int],
        user_performing_action: DATestUser,
    ) -> SkillResponse:
        share_req = SkillShareRequest(
            group_shares=[
                SkillGroupShareRequest(
                    group_id=group_id,
                    permission=SkillSharePermission.VIEWER,
                )
                for group_id in group_ids
            ],
        )
        response = client.patch(
            f"{API_SERVER_URL}/plugins/{skill.id}/share",
            json=share_req.model_dump(mode="json", exclude_none=True),
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        return _response_model(response, SkillResponse)

    @staticmethod
    def delete_custom(
        skill: SkillResponse,
        user_performing_action: DATestUser,
    ) -> None:
        response = client.delete(
            f"{API_SERVER_URL}/plugins/{skill.id}",
            headers=user_performing_action.headers,
        )
        response.raise_for_status()

    @staticmethod
    def list_all(
        user_performing_action: DATestUser,
    ) -> SkillsList:
        response = client.get(
            f"{API_SERVER_URL}/plugins",
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        return _response_model(response, SkillsList)

    @staticmethod
    def list_for_user(
        user_performing_action: DATestUser,
    ) -> SkillsList:
        response = client.get(
            f"{API_SERVER_URL}/plugins",
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        return _response_model(response, SkillsList)

    @staticmethod
    def set_enabled(
        skill: SkillResponse,
        user_performing_action: DATestUser,
        enabled: bool,
    ) -> SkillResponse:
        response = client.put(
            f"{API_SERVER_URL}/plugins/{skill.id}/enabled",
            json={"enabled": enabled},
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        return _response_model(response, SkillResponse)

    @staticmethod
    def get_for_user(
        skill_id: str | UUID,
        user_performing_action: DATestUser,
    ) -> SkillResponse:
        response = client.get(
            f"{API_SERVER_URL}/plugins/{skill_id}",
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        return _response_model(response, SkillResponse)

    @staticmethod
    def preview(
        skill_id: str | UUID,
        user_performing_action: DATestUser,
    ) -> SkillPreviewResponse:
        response = client.get(
            f"{API_SERVER_URL}/plugins/{skill_id}/preview",
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        return _response_model(response, SkillPreviewResponse)

    @staticmethod
    def get_editable(
        skill_id: str | UUID,
        user_performing_action: DATestUser,
    ) -> SkillEditableDetailResponse:
        response = client.get(
            f"{API_SERVER_URL}/plugins/{skill_id}/edit",
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        return _response_model(response, SkillEditableDetailResponse)

    @staticmethod
    def share(
        skill: SkillResponse,
        user_performing_action: DATestUser,
        *,
        is_public: bool | None = None,
        public_permission: SkillSharePermission | None = None,
        user_shares: Sequence[SkillUserShareRequest] | None = None,
        group_shares: Sequence[SkillGroupShareRequest] | None = None,
    ) -> SkillResponse:
        org_public_permission: SkillSharePermission | None = None
        include_org_visibility = is_public is not None or public_permission is not None
        if public_permission is not None:
            org_public_permission = public_permission
        elif is_public is True:
            org_public_permission = SkillSharePermission.VIEWER

        # Constructor kwargs land in model_fields_set even when None, so only
        # pass fields the caller actually set — an explicit null
        # public_permission would revoke org-wide access.
        share_fields: dict[str, object] = {}
        if user_shares is not None:
            share_fields["user_shares"] = list(user_shares)
        if group_shares is not None:
            share_fields["group_shares"] = list(group_shares)
        if include_org_visibility:
            share_fields["public_permission"] = org_public_permission
        share_req = SkillShareRequest.model_validate(share_fields)

        response = client.patch(
            f"{API_SERVER_URL}/plugins/{skill.id}/share",
            json=share_req.model_dump(mode="json", exclude_unset=True),
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        return _response_model(response, SkillResponse)

    @staticmethod
    def transfer_ownership(
        skill: SkillResponse,
        new_owner_user_id: UUID | str,
        user_performing_action: DATestUser,
    ) -> SkillResponse:
        transfer_req = TransferSkillOwnershipRequest(
            new_owner_user_id=UUID(str(new_owner_user_id))
        )
        response = client.post(
            f"{API_SERVER_URL}/plugins/{skill.id}/transfer-ownership",
            json=transfer_req.model_dump(mode="json"),
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        return _response_model(response, SkillResponse)

    @staticmethod
    def create_personal(
        user_performing_action: DATestUser,
        *,
        name: str | None = None,
        description: str | None = None,
        bundle_bytes: bytes | None = None,
        filename: str | None = None,
        auto_enable: bool = True,
    ) -> SkillResponse:
        name = name or f"personal-skill-{uuid4().hex[:8]}"
        if bundle_bytes is None:
            bundle_bytes = build_minimal_bundle(name, description=description)

        headers = dict(user_performing_action.headers)
        headers.pop("Content-Type", None)

        response = client.post(
            f"{API_SERVER_URL}/plugins/skill-bundle",
            files={
                "auto_enable": (None, str(auto_enable).lower(), None),
                "bundle": (
                    filename or f"{name}.zip",
                    io.BytesIO(bundle_bytes),
                    "application/zip",
                ),
            },
            headers=headers,
        )
        response.raise_for_status()
        return _response_model(response, SkillResponse)

    @staticmethod
    def replace_personal_bundle(
        skill: SkillResponse,
        bundle_bytes: bytes,
        user_performing_action: DATestUser,
    ) -> SkillResponse:
        headers = dict(user_performing_action.headers)
        headers.pop("Content-Type", None)

        response = client.put(
            f"{API_SERVER_URL}/plugins/{skill.id}/bundle",
            files={
                "bundle": (
                    f"{skill.name}.zip",
                    io.BytesIO(bundle_bytes),
                    "application/zip",
                )
            },
            headers=headers,
        )
        response.raise_for_status()
        return _response_model(response, SkillResponse)

    @staticmethod
    def patch_personal(
        skill: SkillResponse,
        user_performing_action: DATestUser,
        patch_req: SkillPatchRequest,
    ) -> SkillResponse:
        response = client.patch(
            f"{API_SERVER_URL}/plugins/{skill.id}",
            json=patch_req.model_dump(
                mode="json",
                exclude_unset=True,
            ),
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        return _response_model(response, SkillResponse)

    @staticmethod
    def delete_personal(
        skill: SkillResponse,
        user_performing_action: DATestUser,
    ) -> None:
        response = client.delete(
            f"{API_SERVER_URL}/plugins/{skill.id}",
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
