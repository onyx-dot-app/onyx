from uuid import UUID

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from ee.onyx.db.user_group import picks_from_every_user_group
from ee.onyx.utils.tier import get_tier
from onyx.db.enums import HostedPageShareRole
from onyx.db.hosted_page import (
    GROUP_SHARES_NEED_ENTERPRISE,
    upsert_page_share__no_commit,
)
from onyx.db.models import HostedPage__UserGroup, User
from onyx.db.persona_sharing import get_user_group_ids_for_user
from onyx.db.user_group import assert_not_shared_with_default_group
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.settings.models import Tier
from onyx.server.settings.tier_order import tier_at_least

_NO_PAGE_OR_GROUP = "The artifact or the group does not exist."


def group_shares_apply() -> bool:
    """Reached through `fetch_versioned_implementation`. DO NOT REMOVE."""
    return tier_at_least(get_tier(), Tier.ENTERPRISE)


def set_page_group_share__no_commit(
    db_session: Session,
    artifact_id: UUID,
    group_id: int,
    role: HostedPageShareRole,
    shared_by: User,
) -> None:
    """A group that the group picker does not give `shared_by` reads as no
    group, so a share shows nobody the name of a group of other users.
    Reached through `fetch_versioned_implementation`. DO NOT REMOVE."""
    if not group_shares_apply():
        raise OnyxError(
            OnyxErrorCode.FEATURE_NOT_AVAILABLE, GROUP_SHARES_NEED_ENTERPRISE
        )
    if not (
        picks_from_every_user_group(shared_by)
        or group_id in get_user_group_ids_for_user(db_session, shared_by.id)
    ):
        raise OnyxError(OnyxErrorCode.NOT_FOUND, _NO_PAGE_OR_GROUP)
    assert_not_shared_with_default_group(db_session, [group_id], can_be_public=False)
    upsert_page_share__no_commit(
        db_session,
        insert(HostedPage__UserGroup).values(
            artifact_id=artifact_id, user_group_id=group_id, role=role
        ),
        _NO_PAGE_OR_GROUP,
    )
