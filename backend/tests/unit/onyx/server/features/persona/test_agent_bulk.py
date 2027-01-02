"""Admin → Agents bulk actions report each agent's outcome."""

from unittest.mock import MagicMock, patch

from onyx.db.enums import PersonaSharePermission
from onyx.server.features.persona import api
from onyx.server.features.persona.models import (
    AgentBulkShareRequest,
    AgentBulkSharing,
    PersonaGroupShareRequest,
)


def test_a_group_share_on_a_build_without_groups_fails_only_that_agent() -> None:
    """Without group sharing, a group share raises NotImplementedError for
    that agent. The other agents still change, and the response says which
    failed."""
    request = AgentBulkShareRequest(
        persona_ids=[1, 2],
        action="share",
        sharing=AgentBulkSharing(
            group_shares=[
                PersonaGroupShareRequest(
                    group_id=3, permission=PersonaSharePermission.VIEWER
                )
            ]
        ),
    )
    db_session = MagicMock()
    with patch.object(
        api,
        "_share_one_agent",
        side_effect=[NotImplementedError("no groups"), None],
    ):
        response = api.bulk_update_agents(request, MagicMock(), db_session)

    assert response.succeeded == [2]
    assert [failure.persona_id for failure in response.failed] == [1]
    db_session.rollback.assert_called_once()
