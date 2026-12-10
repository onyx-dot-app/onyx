"""The getting-started checklist: which steps the playground creator has done.
Computed on each request from what exists, never stored."""

from uuid import UUID

from sqlalchemy.orm import Session

from onyx.auth.invited_users import get_invited_users
from onyx.db.connector_credential_pair import (
    has_added_cc_pairs,
    has_first_index_pending_cc_pairs,
    has_indexed_added_cc_pairs,
)
from onyx.db.federated import has_federated_connectors
from onyx.db.persona import has_custom_personas
from onyx.db.playground_checklist import (
    has_asked_question,
    has_published_file,
    has_scheduled_task,
    has_teammate,
)
from onyx.microvm.availability import sandbox_tools_available
from onyx.server.features.playground_onboarding.models import (
    ChecklistStatus,
    ChecklistSteps,
)


def checklist_status(db_session: Session, owner_user_id: UUID) -> ChecklistStatus:
    added_pairs = has_added_cc_pairs(db_session)
    question = has_asked_question(db_session, owner_user_id)
    return ChecklistStatus(
        steps=ChecklistSteps(
            # A federated source is searched live, so it has no pair.
            source=added_pairs or has_federated_connectors(db_session),
            question=question,
            file=has_published_file(db_session, owner_user_id),
            agent=has_custom_personas(db_session),
            scheduled_task=has_scheduled_task(db_session, owner_user_id),
            invite=bool(get_invited_users()) or has_teammate(db_session),
        ),
        sandbox_available=sandbox_tools_available(),
        # Only read while the card can show it: before the first question.
        still_indexing=added_pairs
        and not question
        and has_first_index_pending_cc_pairs(db_session)
        and not has_indexed_added_cc_pairs(db_session),
    )
