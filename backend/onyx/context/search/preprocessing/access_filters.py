from sqlalchemy.orm import Session

from onyx.access.access import get_acl_for_user
from onyx.access.cc_pair_access import get_cc_pair_access_mode
from onyx.access.utils import EXTERNAL_GROUP_ACL_PREFIX, USER_EMAIL_ACL_PREFIX
from onyx.context.search.models import (
    CCPairAccessFilter,
    CCPairAccessMode,
    UserAccessFilters,
)
from onyx.db.connector_credential_pair import (
    get_cc_pair_access_sets_for_user,
    has_guarded_cc_pairs,
)
from onyx.db.models import User
from onyx.utils.variable_functionality import fetch_ee_implementation_or_noop


def build_access_filters_for_user(user: User, session: Session) -> UserAccessFilters:
    user_acl = get_acl_for_user(user, session)
    return UserAccessFilters(
        access_control_list=list(user_acl),
        cc_pair_access=_build_cc_pair_access_filter(user, user_acl, session),
        recheck_candidate_cc_pair_ids=fetch_ee_implementation_or_noop(
            "onyx.personal_index.recheck.filters",
            "get_recheck_candidate_cc_pair_ids",
            [],
        )(user, session),
    )


def _build_cc_pair_access_filter(
    user: User, user_acl: set[str], db_session: Session
) -> CCPairAccessFilter | None:
    mode = get_cc_pair_access_mode(db_session)
    if mode == CCPairAccessMode.BACKFILL_PENDING and not has_guarded_cc_pairs(
        db_session
    ):
        return None
    access_sets = get_cc_pair_access_sets_for_user(db_session, user)
    if (
        mode == CCPairAccessMode.BACKFILL_PENDING
        and not access_sets.hidden_restricted_cc_pair_ids
    ):
        return None
    return CCPairAccessFilter(
        mode=mode,
        open_cc_pair_ids=sorted(access_sets.open_cc_pair_ids),
        acl_cc_pair_ids=sorted(access_sets.acl_cc_pair_ids),
        user_acl=sorted(
            entry
            for entry in user_acl
            if entry.startswith((USER_EMAIL_ACL_PREFIX, EXTERNAL_GROUP_ACL_PREFIX))
        ),
        hidden_restricted_cc_pair_ids=sorted(access_sets.hidden_restricted_cc_pair_ids),
    )
