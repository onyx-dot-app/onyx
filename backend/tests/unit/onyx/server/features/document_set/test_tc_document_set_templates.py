from contextlib import AbstractContextManager
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from onyx.db.enums import PermissionAuthority
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.features.document_set import api
from onyx.server.features.document_set.models import DocumentSetUpdateRequest


def _with_authority(authority: PermissionAuthority) -> AbstractContextManager[Any]:
    return patch.object(api, "has_permission", return_value=authority)


@pytest.mark.parametrize(
    "requested,current",
    [([7], []), ([], [7]), ([7, 8], [7])],
)
def test_scoped_manager_cannot_change_templates(
    requested: list[int], current: list[int]
) -> None:
    with _with_authority(PermissionAuthority.SCOPED), pytest.raises(OnyxError) as exc:
        api._assert_may_link_templates(
            MagicMock(), requested=requested, current=current
        )
    assert exc.value.error_code == OnyxErrorCode.INSUFFICIENT_PERMISSIONS


@pytest.mark.parametrize("requested", [None, [7]])
def test_scoped_manager_may_keep_templates(requested: list[int] | None) -> None:
    with _with_authority(PermissionAuthority.SCOPED):
        api._assert_may_link_templates(MagicMock(), requested=requested, current=[7])


def test_admin_may_change_templates() -> None:
    with _with_authority(PermissionAuthority.GLOBAL):
        api._assert_may_link_templates(MagicMock(), requested=[8], current=[7])


def test_audit_event_names_the_templates() -> None:
    request = DocumentSetUpdateRequest(
        id=1,
        name="set",
        description="",
        cc_pair_ids=[],
        template_connector_ids=[7],
        is_public=True,
        users=[],
        groups=[],
    )
    with (
        patch.object(api, "emit_audit_event") as emit,
        patch.object(api, "actor_from_user"),
    ):
        api._emit_document_set_event(
            api.AuditAction.DOCUMENT_SET_UPDATE, MagicMock(), 1, request
        )
    assert emit.call_args.kwargs["extra"]["template_connector_ids"] == [7]
