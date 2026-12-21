"""In a tenant, the response continues after the user approves a tool call."""

import json
from collections.abc import Callable, Iterator
from uuid import uuid4

import httpx2
import pytest

from ee.onyx.db.user_tenant_mapping import get_tenant_id_for_email
from onyx.chat.run_store import RESUME_FAILED_MESSAGE
from onyx.db.engine.sql_engine import get_session_with_tenant
from onyx.db.enums import ModelRole
from onyx.db.llm import set_role_model, upsert_llm_provider
from onyx.llm.constants import LlmProviderNames
from onyx.server.manage.llm.models import (
    LLMProviderUpsertRequest,
    ModelConfigurationUpsertRequest,
)
from onyx.server.query_and_chat.models import CurrentStreamInfo, SendMessageRequest
from onyx.server.query_and_chat.streaming_models import (
    AWAITING_USER,
    OverallStop,
    Packet,
    PacketObj,
    ToolApprovalRequest,
)
from onyx.utils.url import OutboundSSRFParams
from tests.integration.common_utils.managers.chat import ChatSessionManager
from tests.integration.common_utils.managers.mock_llm import (
    MOCK_LLM_API_KEY,
    MOCK_LLM_MAX_INPUT_TOKENS,
    MOCK_LLM_MODEL_NAME,
    MockLLMScript,
    program_call_result,
    tool_call_reply,
)
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.mock_services.mock_llm_server.models import (
    Reply,
    RequestConditions,
    ToolCall,
)

_SCHEDULE = (
    "BEGIN:VEVENT\nDTSTART;TZID=Europe/Berlin:20300107T090000\n"
    "RRULE:FREQ=WEEKLY;BYDAY=MO\nEND:VEVENT"
)


@pytest.fixture
def _llm_reaches_loopback(monkeypatch: pytest.MonkeyPatch) -> None:
    """The mock LLM listens on loopback, which multi-tenant refuses for an
    admin-configured base URL. The api_server runs in this process, so this
    gives its LiteLLM requests the self-hosted policy for one test."""
    monkeypatch.setattr(
        "onyx.llm.litellm_singleton.ssrf_guard._POLICY",
        OutboundSSRFParams(
            allow_private_network=True,
            block_loopback_and_link_local=False,
            block_link_local_only=True,
        ),
    )


def _use_mock_llm(tenant_id: str, api_base: str) -> None:
    """Make the mock LLM the tenant's chat model. The admin API refuses a
    loopback base URL in a multi-tenant deployment, so this writes the
    provider to the tenant's schema."""
    with get_session_with_tenant(tenant_id=tenant_id) as db_session:
        provider = upsert_llm_provider(
            LLMProviderUpsertRequest(
                name=f"mock-llm-{uuid4().hex[:8]}",
                provider=LlmProviderNames.OPENAI_COMPATIBLE,
                api_key=MOCK_LLM_API_KEY,
                api_base=api_base,
                is_public=True,
                groups=[],
                model_configurations=[
                    ModelConfigurationUpsertRequest(
                        name=MOCK_LLM_MODEL_NAME,
                        is_enabled=True,
                        max_input_tokens=MOCK_LLM_MAX_INPUT_TOKENS,
                    )
                ],
            ),
            db_session,
        )
        set_role_model(db_session, ModelRole.CHAT, provider.id, MOCK_LLM_MODEL_NAME)


def _packets(response: httpx2.Response) -> Iterator[tuple[str, PacketObj]]:
    response.raise_for_status()
    for line in response.iter_lines():
        data = json.loads(line) if line else {}
        if "obj" in data:
            yield line, Packet.model_validate(data).obj


def test_approved_tool_call_continues_the_response(
    reset_multitenant: None,  # noqa: ARG001
    _llm_reaches_loopback: None,
    new_mock_llm_script: Callable[[], MockLLMScript],
    streaming_api: str,
) -> None:
    """The model asks to create a scheduled task, which waits for approval.
    After the approval, the response continues to its answer."""
    unique = uuid4().hex
    admin = UserManager.create(
        name=f"test_{unique}", email=f"test_{unique}@example.com"
    )
    mock_llm = new_mock_llm_script()
    _use_mock_llm(get_tenant_id_for_email(admin.email), mock_llm.api_base)
    mock_llm.conversation(
        unique,
        tool_call_reply(
            ToolCall(
                id="create",
                name="automations_create",
                arguments={
                    "title": "Weekly notes",
                    "prompt": "Write the weekly notes.",
                    "schedule": _SCHEDULE,
                    "timing_mode": "flexible_schedule",
                },
            ),
            print_results=True,
        ),
        Reply(
            text="Created it.",
            conditions=RequestConditions(has_results_for=["create"]),
        ),
        conditions=RequestConditions(prompt_contains=[unique]),
    )
    session = ChatSessionManager.create(user_performing_action=admin)
    with httpx2.Client(
        base_url=streaming_api, headers=admin.headers, cookies=admin.cookies, timeout=60
    ) as http:
        request = SendMessageRequest(
            chat_session_id=session.id, message=f"Weekly notes. {unique}"
        )
        with http.stream(
            "POST", "/chat/send-chat-message", json=request.model_dump(mode="json")
        ) as response:
            first = [packet for _, packet in _packets(response)]
        assert [p.stop_reason for p in first if isinstance(p, OverallStop)] == [
            AWAITING_USER
        ]
        [asked] = [p for p in first if isinstance(p, ToolApprovalRequest)]

        decided = http.post(
            f"/chat/approvals/{asked.approval_id}/decision",
            json={"decision": "approve_once"},
        )
        decided.raise_for_status()
        stream = CurrentStreamInfo.model_validate(decided.json()["continuation"])
        with http.stream(
            "GET",
            f"/chat/chat-session/{session.id}/resume-stream",
            params={"cursor": 0, "stream_id": stream.stream_id},
        ) as response:
            continued = list(_packets(response))

        assert not any(RESUME_FAILED_MESSAGE in line for line, _ in continued)
        assert [p.stop_reason for _, p in continued if isinstance(p, OverallStop)][
            -1
        ] == "finished"
        created = program_call_result(mock_llm.requests_in(unique)[-1], "create")
        assert created is not None
        http.delete(
            f"/scheduled-tasks/{json.loads(created)['automation']['id']}"
        ).raise_for_status()
