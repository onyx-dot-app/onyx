import os
from datetime import datetime, timezone

import pytest
from sqlalchemy import select, update

from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.models import Document
from tests.daily.connectors.jira.issue_grant_fixture import (
    ASSIGNEE_EMAIL,
    FIELD_USER_EMAIL,
    ISSUE_ASSIGNEE,
    ISSUE_GROUP_FIELD,
    ISSUE_NO_GRANT,
    ISSUE_USER_FIELD,
)
from tests.integration.common_utils.document_acl import (
    get_all_connector_documents,
    get_user_document_access_via_acl,
)
from tests.integration.common_utils.managers.cc_pair import CCPairManager
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.test_models import DATestUser
from tests.integration.connector_job_tests.jira.conftest import JiraTestEnvSetupTuple


def _visible_issues(user: DATestUser, summaries: dict[str, str]) -> set[str]:
    with get_session_with_current_tenant() as db_session:
        doc_ids = get_user_document_access_via_acl(user, list(summaries), db_session)
    # Membership of the Jira test group is not part of the fixture.
    return {summaries[doc_id] for doc_id in doc_ids} - {ISSUE_GROUP_FIELD}


@pytest.mark.skipif(
    os.environ.get("RUN_EE_TESTS", "").lower() != "true",
    reason="Jira permission sync is enterprise only",
)
def test_jira_permission_sync_full(
    reset: None,  # noqa: ARG001
    jira_test_env_setup: JiraTestEnvSetupTuple,
) -> None:
    (
        admin_user,
        credential,
        connector,
        cc_pair,
    ) = jira_test_env_setup
    field_user = UserManager.create(email=FIELD_USER_EMAIL)
    assignee = UserManager.create(email=ASSIGNEE_EMAIL)

    # Beat starts a first sync when indexing ends. Let it finish, so it does not
    # overlap with the sync under test.
    CCPairManager.wait_for_sync(
        cc_pair=cc_pair,
        after=datetime.fromtimestamp(0, tz=timezone.utc),
        user_performing_action=admin_user,
        should_wait_for_index_sync=False,
    )

    # Indexing and the first sync store the access of each issue. Clear it, so
    # that only the sync under test can put it back.
    with get_session_with_current_tenant() as db_session:
        doc_ids = get_all_connector_documents(cc_pair, db_session)
        summaries = {
            doc_id: semantic_id.split(": ", 1)[1]
            for doc_id, semantic_id in db_session.execute(
                select(Document.id, Document.semantic_id).where(
                    Document.id.in_(doc_ids)
                )
            )
        }
        db_session.execute(
            update(Document)
            .where(Document.id.in_(doc_ids))
            .values(
                external_user_emails=[], external_user_group_ids=[], is_public=False
            )
        )
        db_session.commit()
    assert set(summaries.values()) == {
        ISSUE_USER_FIELD,
        ISSUE_GROUP_FIELD,
        ISSUE_ASSIGNEE,
        ISSUE_NO_GRANT,
    }
    assert _visible_issues(admin_user, summaries) == set()

    before = datetime.now(tz=timezone.utc)
    CCPairManager.sync(
        cc_pair=cc_pair,
        user_performing_action=admin_user,
    )
    CCPairManager.wait_for_sync(
        cc_pair=cc_pair,
        after=before,
        doc_ids=doc_ids,
        user_performing_action=admin_user,
    )

    # The CI account is the reporter of each issue.
    assert _visible_issues(admin_user, summaries) == {
        ISSUE_USER_FIELD,
        ISSUE_ASSIGNEE,
        ISSUE_NO_GRANT,
    }
    assert _visible_issues(field_user, summaries) == {ISSUE_USER_FIELD}
    assert _visible_issues(assignee, summaries) == {ISSUE_ASSIGNEE}
