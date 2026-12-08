import os
from datetime import datetime

import pytest

from onyx.configs.constants import QAFeedbackType
from tests.integration.common_utils.managers.query_history import QueryHistoryManager
from tests.integration.common_utils.test_models import DAQueryHistoryEntry, DATestUser
from tests.integration.tests.query_history.utils import (
    setup_chat_sessions_with_different_feedback,
)


def _verify_query_history_pagination(
    chat_sessions: list[DAQueryHistoryEntry],
    user_performing_action: DATestUser,
    page_size: int = 5,
    feedback_type: QAFeedbackType | None = None,
    start_time: datetime | None = None,
    end_time: datetime | None = None,
) -> None:
    retrieved_sessions: list[str] = []

    for i in range(0, len(chat_sessions), page_size):
        paginated_result = QueryHistoryManager.get_query_history_page(
            page_num=i // page_size,
            page_size=page_size,
            feedback_type=feedback_type,
            start_time=start_time,
            end_time=end_time,
            user_performing_action=user_performing_action,
        )

        assert paginated_result.total_items == len(chat_sessions)
        assert len(paginated_result.items) == min(page_size, len(chat_sessions) - i)
        retrieved_sessions.extend(
            [str(session.id) for session in paginated_result.items]
        )

    all_expected_sessions = {str(session.id) for session in chat_sessions}
    all_retrieved_sessions = set(retrieved_sessions)

    assert all_expected_sessions == all_retrieved_sessions


@pytest.mark.skipif(
    os.environ.get("RUN_EE_TESTS", "").lower() != "true",
    reason="Query history tests are enterprise only",
)
def test_query_history_pagination(reset: None) -> None:  # noqa: ARG001
    (
        admin_user,
        chat_sessions_by_feedback_type,
    ) = setup_chat_sessions_with_different_feedback()

    all_chat_sessions = []
    for chat_sessions in chat_sessions_by_feedback_type.values():
        all_chat_sessions.extend(chat_sessions)

    print("Verifying basic pagination with page size 5")
    _verify_query_history_pagination(
        chat_sessions=all_chat_sessions,
        page_size=5,
        user_performing_action=admin_user,
    )
    print("Verifying basic pagination with page size 10")
    _verify_query_history_pagination(
        chat_sessions=all_chat_sessions,
        page_size=10,
        user_performing_action=admin_user,
    )

    print("Verifying pagination with feedback type LIKE")
    liked_sessions = chat_sessions_by_feedback_type[QAFeedbackType.LIKE]
    _verify_query_history_pagination(
        chat_sessions=liked_sessions,
        feedback_type=QAFeedbackType.LIKE,
        user_performing_action=admin_user,
    )

    print("Verifying pagination with feedback type DISLIKE")
    disliked_sessions = chat_sessions_by_feedback_type[QAFeedbackType.DISLIKE]
    _verify_query_history_pagination(
        chat_sessions=disliked_sessions,
        feedback_type=QAFeedbackType.DISLIKE,
        user_performing_action=admin_user,
    )

    print("Verifying pagination with feedback type MIXED")
    mixed_sessions = chat_sessions_by_feedback_type[QAFeedbackType.MIXED]
    _verify_query_history_pagination(
        chat_sessions=mixed_sessions,
        feedback_type=QAFeedbackType.MIXED,
        user_performing_action=admin_user,
    )

    print("Verifying pagination with page size 3")
    _verify_query_history_pagination(
        chat_sessions=all_chat_sessions,
        page_size=3,
        user_performing_action=admin_user,
    )

    print("Verifying pagination with page size 50")
    _verify_query_history_pagination(
        chat_sessions=all_chat_sessions,
        page_size=50,
        user_performing_action=admin_user,
    )
