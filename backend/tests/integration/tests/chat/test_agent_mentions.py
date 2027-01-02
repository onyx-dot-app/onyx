"""`@` in an existing chat runs each named agent as a subagent for that
message: the agent answers with its own prompt and model and sees the chat,
the chat's agent stays the one that answers, and continues only when the
message asks for more."""

import io
import json
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

import pytest
from httpx2 import HTTPStatusError
from PIL import Image
from sqlalchemy import select
from tenacity import Retrying, retry_if_result, stop_before_delay, wait_fixed

from onyx.chat.mention_models import AgentMention
from onyx.configs.constants import MessageType
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.models import ChatMessage, ChatSession
from onyx.prompts.chat_prompts import (
    MENTION_ONLY_FIRST_TASK,
    MENTION_ONLY_TASK,
    MENTION_RESULT_NOTE,
    MENTION_STOPPED_NOTE,
)
from onyx.tools.constants import ASK_MENTIONED_AGENT_TOOL_NAME
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.chat import ChatSessionManager
from tests.integration.common_utils.managers.file import FileManager
from tests.integration.common_utils.managers.llm_provider import LLMProviderManager
from tests.integration.common_utils.managers.mock_llm import (
    MOCK_LLM_MODEL_NAME,
    MockLLMScript,
)
from tests.integration.common_utils.managers.persona import PersonaManager
from tests.integration.common_utils.managers.project import ProjectManager
from tests.integration.common_utils.test_models import (
    DATestChatSession,
    DATestPersona,
    DATestUser,
)
from tests.integration.mock_services.mock_google_drive_server.mock_gdrive.content import (
    DocBody,
    render_pdf,
)
from tests.integration.mock_services.mock_llm_server.models import (
    RecordedRequest,
    Reply,
    RequestConditions,
    ToolCall,
)

AGENT_MODEL_NAME = "agent-mock-model"
OTHER_AGENT_NOTE = "not you, wrote the next answer"
REVIEWER_PROMPT = "You are the reviewer agent."
POET_PROMPT = "You are the poet agent."


def _send(
    user: DATestUser,
    chat_session: DATestChatSession,
    message: str,
    agents: tuple[DATestPersona, ...] = (),
    parent_message_id: int | None = None,
) -> str:
    response = ChatSessionManager.send_message(
        chat_session_id=chat_session.id,
        message=message,
        user_performing_action=user,
        parent_message_id=parent_message_id,
        mentions=[AgentMention(persona_id=agent.id) for agent in agents],
    )
    assert response.error is None, response.error
    return response.full_message


def _agent(user: DATestUser, mock_llm: MockLLMScript, prompt: str) -> DATestPersona:
    provider = LLMProviderManager.create(
        user,
        api_base=mock_llm.api_base,
        default_model_name=AGENT_MODEL_NAME,
        set_as_default=False,
    )
    return PersonaManager.create(
        user_performing_action=user,
        system_prompt=prompt,
        default_model_configuration_id=provider.model_configuration_ids[0],
    )


def _messages(request: RecordedRequest) -> list[tuple[str, str]]:
    return [(m.role, m.content or "") for m in request.messages]


def _count(request: RecordedRequest, text: str) -> int:
    return sum(content.count(text) for _, content in _messages(request))


def _text_before(request: RecordedRequest, answer: str) -> str:
    """The last user message before the assistant message `answer`."""
    messages = _messages(request)
    index = next(
        i
        for i, (role, content) in enumerate(messages)
        if role == "assistant" and answer in content
    )
    return next(c for r, c in reversed(messages[:index]) if r == "user")


def test_a_named_agent_answers_as_a_subagent_and_the_chat_agent_stays(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
) -> None:
    reviewer = _agent(admin_user, mock_llm, REVIEWER_PROMPT)
    mock_llm.conversation(
        "chat",
        Reply(text="Onyx one."),
        # @reviewer: the reviewer answers, and Onyx adds nothing.
        Reply(text="Reviewer two."),
        Reply(text=""),
        Reply(text="Onyx three."),
        # @reviewer again, and the message asks Onyx for more.
        Reply(text="Reviewer four."),
        Reply(text="Onyx adds five."),
    )
    chat = ChatSessionManager.create(user_performing_action=admin_user)
    _send(admin_user, chat, "First question")
    _send(admin_user, chat, f"@{reviewer.name} check this", (reviewer,))
    _send(admin_user, chat, "Next question")
    _send(admin_user, chat, f"@{reviewer.name} check again, then sum up", (reviewer,))

    one, reviewer_two, root_two, three, reviewer_four, root_four = mock_llm.requests_in(
        "chat"
    )
    # The named agent runs with its own prompt and model; the chat's agent
    # keeps its own.
    for request, is_reviewer in (
        (one, False),
        (reviewer_two, True),
        (root_two, False),
        (three, False),
        (reviewer_four, True),
        (root_four, False),
    ):
        assert (REVIEWER_PROMPT in request.prompt_text) is is_reviewer
        model = AGENT_MODEL_NAME if is_reviewer else MOCK_LLM_MODEL_NAME
        assert request.body["model"] == model
    # The chat's agent offers the same tools with and without a mention, so
    # its cached prompt does not change between turns.
    assert ASK_MENTIONED_AGENT_TOOL_NAME in one.tools
    assert one.tools == root_two.tools == three.tools
    # The reviewer sees the chat, with Onyx's answer labelled as another's.
    assert OTHER_AGENT_NOTE in _text_before(reviewer_two, "Onyx one.")
    # Onyx reads the answer once, in the same turn, with the note.
    assert _count(root_two, "Reviewer two.") == 1
    note = MENTION_RESULT_NOTE.format(name=reviewer.name)
    assert _count(root_two, note) == 1
    # Later, Onyx reads it as the reviewer's answer, once, after its name.
    assert _count(three, "Reviewer two.") == 1
    label = _text_before(three, "Reviewer two.")
    assert OTHER_AGENT_NOTE in label and f"<name>{reviewer.name}</name>" in label
    assert _count(three, note) == 0
    # A second @ sees its own earlier answer as its own, once, unlabelled.
    assert _count(reviewer_four, "Reviewer two.") == 1
    assert OTHER_AGENT_NOTE not in _text_before(reviewer_four, "Reviewer two.")
    assert OTHER_AGENT_NOTE in _text_before(reviewer_four, "Onyx three.")

    history = ChatSessionManager.get_chat_history(chat, admin_user)
    answers = [m for m in history if m.message_type == MessageType.ASSISTANT]
    # One answer of the chat's agent per question; the named answers are
    # saved in its text under the agent's name.
    assert [m.persona_id for m in answers] == [0, 0, 0, 0]
    assert answers[1].message == f"{reviewer.name}:\nReviewer two."
    assert answers[3].message == f"{reviewer.name}:\nReviewer four.\n\nOnyx adds five."
    questions = [m for m in history if m.message_type == MessageType.USER]
    assert [m.model_dump() for m in questions[1].mentions] == [
        {"type": "agent", "persona_id": reviewer.id, "name": reviewer.name}
    ]
    with get_session_with_current_tenant() as db_session:
        children = db_session.scalars(
            select(ChatSession)
            .join(ChatMessage, ChatMessage.id == ChatSession.spawned_by_message_id)
            .where(ChatMessage.chat_session_id == UUID(str(chat.id)))
        ).all()
        assert sorted(child.agent_type or "" for child in children) == [
            f"mention:{reviewer.id}",
            f"mention:{reviewer.id}",
        ]
        assert {child.persona_id for child in children} == {reviewer.id}


def test_several_agents_answer_in_parallel_and_a_name_alone_asks_the_latest(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
) -> None:
    reviewer = _agent(admin_user, mock_llm, REVIEWER_PROMPT)
    poet = _agent(admin_user, mock_llm, POET_PROMPT)
    mock_llm.conversation(
        "chat",
        Reply(text="Onyx one."),
        Reply(text="Agent answer.", required=True),
        Reply(text="Agent answer.", required=True),
    )
    chat = ChatSessionManager.create(user_performing_action=admin_user)
    _send(admin_user, chat, "What is a haiku?")
    _send(admin_user, chat, f"@{reviewer.name} @{poet.name}", (reviewer, poet))

    # A message of only names gives the root no step of its own.
    _, first, second = mock_llm.requests_in("chat")
    prompts = {REVIEWER_PROMPT in r.prompt_text for r in (first, second)}
    assert prompts == {True, False}
    assert any(POET_PROMPT in r.prompt_text for r in (first, second))
    # A message of only names asks each agent to answer the latest message.
    for request in (first, second):
        assert MENTION_ONLY_TASK in request.prompt_text
    answer = [
        m
        for m in ChatSessionManager.get_chat_history(chat, admin_user)
        if m.message_type == MessageType.ASSISTANT
    ][-1]
    # Saved in mention order.
    assert answer.message == (
        f"{reviewer.name}:\nAgent answer.\n\n{poet.name}:\nAgent answer."
    )


@pytest.mark.parametrize("route", ["send", "queue"])
@pytest.mark.parametrize(
    "case,status,error_code",
    [
        ("private", 403, "AGENT_ACCESS_DENIED"),
        ("project", 400, "AGENT_IN_PROJECT_CHAT"),
        ("too many", 422, "TOO_MANY_AGENT_MENTIONS"),
    ],
)
def test_a_refused_agent_mention_saves_no_message(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
    basic_user: DATestUser,
    mock_llm: MockLLMScript,  # noqa: ARG001
    route: str,
    case: str,
    status: int,
    error_code: str,
) -> None:
    agents = [
        PersonaManager.create(
            user_performing_action=admin_user, is_public=case != "private"
        )
        for _ in range(6 if case == "too many" else 1)
    ]
    user = basic_user if case == "private" else admin_user
    project_id = (
        ProjectManager.create(name="Mentions", user_performing_action=user).id
        if case == "project"
        else None
    )
    chat_session = ChatSessionManager.create(
        user_performing_action=user, project_id=project_id
    )
    body: dict[str, object] = {
        "message": "hello",
        "mentions": [{"type": "agent", "persona_id": a.id} for a in agents],
    }
    if route == "send":
        url = f"{API_SERVER_URL}/chat/send-chat-message"
        body["chat_session_id"] = str(chat_session.id)
    else:
        url = f"{API_SERVER_URL}/chat/chat-session/{chat_session.id}/pending-messages"
        body["delivery"] = "queue"

    response = client.post(url, json=body, headers=user.headers, cookies=user.cookies)

    assert response.status_code == status
    assert response.json()["error_code"] == error_code
    assert ChatSessionManager.get_chat_history(chat_session, user) == []


def test_feedback_on_a_named_agents_answer_is_saved(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
) -> None:
    reviewer = _agent(admin_user, mock_llm, REVIEWER_PROMPT)
    mock_llm.conversation("chat", Reply(text="Reviewer says yes."), Reply(text=""))
    chat = ChatSessionManager.create(user_performing_action=admin_user)
    _send(admin_user, chat, f"@{reviewer.name} OK?", (reviewer,))
    with get_session_with_current_tenant() as db_session:
        child_answer = db_session.scalar(
            select(ChatMessage.id)
            .join(ChatSession, ChatSession.id == ChatMessage.chat_session_id)
            .where(
                ChatSession.agent_type == f"mention:{reviewer.id}",
                ChatMessage.message_type == MessageType.ASSISTANT,
            )
        )
    assert child_answer is not None
    ChatSessionManager.create_chat_message_feedback(
        child_answer, is_positive=True, user_performing_action=admin_user
    )
    # The agents list gives the vote back, as a reload reads it, and says
    # that the user named the agent.
    listed = client.get(
        f"{API_SERVER_URL}/chat/chat-session/{chat.id}/agents",
        headers=admin_user.headers,
        cookies=admin_user.cookies,
    ).json()
    assert [
        (
            agent["named_by_user"],
            agent["answer_run_id"],
            agent["current_feedback"],
            agent["agent_name"],
        )
        for agent in listed
    ] == [(True, child_answer, "like", reviewer.name)]
    # A later response of the agent does not take the answer's vote.
    with get_session_with_current_tenant() as db_session:
        answer = db_session.get_one(ChatMessage, child_answer)
        later = ChatMessage(
            chat_session_id=answer.chat_session_id,
            parent_message_id=child_answer,
            message_type=MessageType.ASSISTANT,
            message="A later report.",
            token_count=0,
        )
        db_session.add(later)
        db_session.commit()
    relisted = client.get(
        f"{API_SERVER_URL}/chat/chat-session/{chat.id}/agents",
        headers=admin_user.headers,
        cookies=admin_user.cookies,
    ).json()
    assert [
        (agent["answer_run_id"], agent["current_feedback"]) for agent in relisted
    ] == [(child_answer, "like")]
    # Once the chat is deleted, its named agent's answer takes no feedback.
    ChatSessionManager.soft_delete(chat, admin_user)
    with pytest.raises(HTTPStatusError) as refused:
        ChatSessionManager.create_chat_message_feedback(
            child_answer, is_positive=False, user_performing_action=admin_user
        )
    assert refused.value.response.status_code == 404


def test_a_first_message_that_only_names_an_agent_asks_it_to_greet(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
) -> None:
    """A message that is only a mention gives the root no step: the agent
    answers, and the turn ends."""
    reviewer = _agent(admin_user, mock_llm, REVIEWER_PROMPT)
    mock_llm.conversation("chat", Reply(text="Hi, I review plans."))
    chat = ChatSessionManager.create(user_performing_action=admin_user)
    answer = _send(admin_user, chat, f"@{reviewer.name}", (reviewer,))

    [named] = mock_llm.requests_in("chat")
    assert _count(named, MENTION_ONLY_FIRST_TASK) == 1
    assert "Hi, I review plans." in answer


def test_a_root_that_calls_end_turn_adds_nothing_and_its_text_stays_hidden(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
) -> None:
    """The root ends its turn with end_turn after the named answer: one
    model call, and the text that it wrote with the call shows nowhere, not
    in the saved text and not in the next turn's history."""
    reviewer = _agent(admin_user, mock_llm, REVIEWER_PROMPT)
    end = ToolCall(id="end-1", name="end_turn", arguments={})
    mock_llm.conversation(
        "chat",
        Reply(
            text="Reviewer says yes.",
            conditions=RequestConditions(prompt_contains=[REVIEWER_PROMPT]),
        ),
        Reply(text="The Reviewer answered fully.", tool_calls=[end]),
    )
    chat = ChatSessionManager.create(user_performing_action=admin_user)
    _send(admin_user, chat, f"@{reviewer.name} is this OK?", (reviewer,))

    assert len(mock_llm.requests_in("chat")) == 2
    history = ChatSessionManager.get_chat_history(chat, admin_user)
    [answer] = [m for m in history if m.message_type == MessageType.ASSISTANT]
    assert answer.message == f"{reviewer.name}:\nReviewer says yes."
    replayed = ChatSessionManager.get_replay_packets(chat.id, admin_user)
    assert any(packet["type"] == "quiet_end" for packet in replayed)

    mock_llm.conversation("next", Reply(text="Sure."))
    _send(admin_user, chat, "Thanks")
    [later] = mock_llm.requests_in("next")
    assert _count(later, "The Reviewer answered fully.") == 0
    assert _count(later, "Reviewer says yes.") == 1


def test_a_roots_own_call_of_the_mention_tool_shows_as_no_named_answer(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
) -> None:
    """The server refuses the root's own call of ask_mentioned_agent. It
    shows no card, and the saved text and history have no answer for it."""
    reviewer = _agent(admin_user, mock_llm, REVIEWER_PROMPT)
    own_call = ToolCall(
        id="model-1", name="ask_mentioned_agent", arguments={"agent_id": 0}
    )
    mock_llm.conversation(
        "chat",
        Reply(
            text="Reviewer says yes.",
            conditions=RequestConditions(prompt_contains=[REVIEWER_PROMPT]),
        ),
        Reply(tool_calls=[own_call]),
        Reply(text="", conditions=RequestConditions(has_results_for=["model-1"])),
    )
    chat = ChatSessionManager.create(user_performing_action=admin_user)
    _send(admin_user, chat, f"@{reviewer.name} is this OK?", (reviewer,))

    history = ChatSessionManager.get_chat_history(chat, admin_user)
    [answer] = [m for m in history if m.message_type == MessageType.ASSISTANT]
    assert answer.message == f"{reviewer.name}:\nReviewer says yes."
    replayed = ChatSessionManager.get_replay_packets(chat.id, admin_user)
    starts = [
        packet
        for packet in replayed
        if packet["type"] == "custom_tool_start"
        and packet["tool_name"] == "ask_mentioned_agent"
    ]
    assert len(starts) == 1


@pytest.mark.parametrize("through_session_info", [False, True])
def test_a_new_chat_of_an_agent_runs_another_named_agent(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
    through_session_info: bool,
) -> None:
    """A chat whose agent the user chose answers with it, and `@B` in its
    first message runs B as a subagent; a new chat made with
    `chat_session_info` takes the mention too. A non-streaming caller gets
    the named answer, also when the root adds nothing."""
    agent = _agent(admin_user, mock_llm, POET_PROMPT)
    reviewer = _agent(admin_user, mock_llm, REVIEWER_PROMPT)
    mock_llm.conversation(
        "chat",
        Reply(
            text="Reviewer says yes.",
            conditions=RequestConditions(prompt_contains=[REVIEWER_PROMPT]),
        ),
        Reply(text="" if through_session_info else "The poet adds a line."),
    )
    body: dict[str, object] = {
        "message": f"@{reviewer.name} is this OK? Then add a line.",
        "stream": False,
        "mentions": [{"type": "agent", "persona_id": reviewer.id}],
    }
    if through_session_info:
        body["chat_session_info"] = {"persona_id": agent.id}
    else:
        body["chat_session_id"] = str(
            ChatSessionManager.create(
                user_performing_action=admin_user, persona_id=agent.id
            ).id
        )

    response = client.post(
        f"{API_SERVER_URL}/chat/send-chat-message",
        json=body,
        headers=admin_user.headers,
        cookies=admin_user.cookies,
    )
    response.raise_for_status()

    answer = response.json()["answer"]
    assert answer == f"{reviewer.name}:\nReviewer says yes." + (
        "" if through_session_info else "\n\nThe poet adds a line."
    )
    root = mock_llm.requests_in("chat")[-1]
    assert POET_PROMPT in root.prompt_text


def test_an_edit_of_the_first_message_runs_the_named_agent_again(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
) -> None:
    reviewer = _agent(admin_user, mock_llm, REVIEWER_PROMPT)
    mock_llm.conversation(
        "chat",
        Reply(text="Reviewer says yes."),
        Reply(text=""),
        Reply(text="Reviewer says no."),
        Reply(text=""),
    )
    chat = ChatSessionManager.create(user_performing_action=admin_user)
    _send(admin_user, chat, f"@{reviewer.name} is this OK?", (reviewer,))
    history = ChatSessionManager.get_chat_history(chat, admin_user)
    [question] = [m for m in history if m.message_type == MessageType.USER]
    # `@` in a new chat calls a subagent: the chat stays Onyx's.
    [answer] = [m for m in history if m.message_type == MessageType.ASSISTANT]
    assert answer.persona_id == 0

    edited = _send(
        admin_user,
        chat,
        f"@{reviewer.name} is this plan OK?",
        (reviewer,),
        question.parent_message_id,
    )

    assert "Reviewer says no." in edited
    # The edit is a first message too: the agent reads no earlier answer.
    edit_request = mock_llm.requests_in("chat")[2]
    assert _count(edit_request, "Reviewer says yes.") == 0


def test_a_root_that_fails_after_the_named_agent_shows_its_error(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
) -> None:
    """Only a normal end counts as "nothing to add". A provider failure of the
    root's own step still shows, after the named agent's answer."""
    reviewer = _agent(admin_user, mock_llm, REVIEWER_PROMPT)
    mock_llm.conversation(
        "chat",
        Reply(text="Reviewer says yes."),
        Reply(text="", error_after_text="The provider is over its quota."),
    )
    chat = ChatSessionManager.create(user_performing_action=admin_user)
    response = ChatSessionManager.send_message(
        chat_session_id=chat.id,
        message=f"@{reviewer.name} is this OK, and then update the summary?",
        user_performing_action=admin_user,
        mentions=[AgentMention(persona_id=reviewer.id)],
    )
    assert response.error is not None
    assert "Reviewer says yes." in response.full_message


def _png() -> bytes:
    image = io.BytesIO()
    Image.new("RGB", (8, 8), (200, 30, 30)).save(image, format="PNG")
    return image.getvalue()


def test_a_named_agent_reads_the_questions_files_and_earlier_ones(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
) -> None:
    """A named agent gets the question's attachments as the chat's agent
    does: a PDF's text, an image, and a file of an earlier message."""
    reviewer = _agent(admin_user, mock_llm, REVIEWER_PROMPT)
    mock_llm.conversation(
        "chat",
        Reply(text="Noted."),
        Reply(text="Reviewer read it."),
        Reply(text=""),
    )
    (notes,), error = FileManager.upload_files(
        [("notes.txt", io.BytesIO(b"Earlier notes say: budget is 40k."))], admin_user
    )
    assert not error
    (contract, chart), error = FileManager.upload_files(
        [
            (
                "contract.pdf",
                io.BytesIO(
                    render_pdf(
                        DocBody(title="Clause seven caps liability", sections=[])
                    )
                ),
            ),
            ("chart.png", io.BytesIO(_png())),
        ],
        admin_user,
    )
    assert not error
    chat = ChatSessionManager.create(user_performing_action=admin_user)
    first = ChatSessionManager.send_message(
        chat_session_id=chat.id,
        message="Keep these notes.",
        user_performing_action=admin_user,
        file_descriptors=[notes],
    )
    assert first.error is None, first.error
    response = ChatSessionManager.send_message(
        chat_session_id=chat.id,
        message=f"@{reviewer.name} review the contract and the chart",
        user_performing_action=admin_user,
        mentions=[AgentMention(persona_id=reviewer.id)],
        file_descriptors=[contract, chart],
    )
    assert response.error is None, response.error

    _, reviewer_request, root_request = mock_llm.requests_in("chat")
    assert REVIEWER_PROMPT in reviewer_request.prompt_text
    for request in (reviewer_request, root_request):
        assert "Clause seven caps liability" in request.prompt_text
        assert "budget is 40k" in request.prompt_text
    root_has_image = "image_url" in json.dumps(root_request.body)
    assert root_has_image
    assert "image_url" in json.dumps(reviewer_request.body)


def test_a_stop_during_a_named_answer_keeps_its_partial_text(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
    basic_user: DATestUser,
    mock_llm: MockLLMScript,
) -> None:
    """The user stops the turn while a named agent writes. The saved text and
    later history keep what the agent wrote, marked as stopped, as the web
    shows it, also after the agent gets a later message. A member names an
    agent that it does not own the same way, and regenerates the question;
    the other tests are the owner's."""
    user = basic_user
    reviewer = _agent(admin_user, mock_llm, REVIEWER_PROMPT)
    gate = f"stop-{uuid4().hex}"
    mock_llm.conversation(
        "chat",
        # Heartbeats while paused let the agent read the stop.
        Reply(
            text="Half of the review. The rest",
            pause_after_first_chunk=gate,
            heartbeat_while_paused=True,
        ),
        conditions=RequestConditions(prompt_contains=[REVIEWER_PROMPT]),
    )
    chat = ChatSessionManager.create(user_performing_action=user)
    with ThreadPoolExecutor(max_workers=1) as executor:
        try:
            held = executor.submit(
                ChatSessionManager.send_message,
                chat_session_id=chat.id,
                message=f"@{reviewer.name} review this",
                user_performing_action=user,
                mentions=[AgentMention(persona_id=reviewer.id)],
            )
            mock_llm.wait_for_requests(
                "chat", 1, timeout=60, failure_message="the agent did not write"
            )
            client.post(
                f"{API_SERVER_URL}/chat/stop-chat-session/{chat.id}",
                headers=user.headers,
                cookies=user.cookies,
            ).raise_for_status()
            _wait_idle(user, chat)
        finally:
            mock_llm.release_gate(gate)
        held.result(timeout=60)

    history = ChatSessionManager.get_chat_history(chat, user)
    [question] = [m for m in history if m.message_type == MessageType.USER]
    [answer] = [m for m in history if m.message_type == MessageType.ASSISTANT]
    assert answer.message.startswith(f"{reviewer.name}:\nHalf")
    assert MENTION_STOPPED_NOTE in answer.message

    # The next turn sends the stopped agent a message, which it answers in
    # its own chat; its earlier answer stays as it was.
    send = ToolCall(
        id="send-1",
        name="send_message",
        arguments={
            "target": f"/root/agent-{reviewer.id}-{answer.id}",
            "message": "Finish the review.",
        },
    )
    mock_llm.conversation(
        "go-on",
        Reply(tool_calls=[send], conditions=RequestConditions(offers=["send_message"])),
        Reply(text="Sent.", conditions=RequestConditions(has_results_for=["send-1"])),
        # The agent's answer starts the root's follow-up turn.
        Reply(text="It finished the review."),
        conditions=RequestConditions(prompt_contains=["Go on"]),
    )
    mock_llm.conversation(
        "rest",
        Reply(text="The rest of the review."),
        conditions=RequestConditions(prompt_contains=["Finish the review."]),
    )
    ChatSessionManager.send_message(chat.id, "Go on", user, accepts_follow_ups=True)
    mock_llm.wait_for_requests(
        "go-on", 3, timeout=60, failure_message="the root did not follow up"
    )
    _wait_idle(user, chat)
    mock_llm.conversation(
        "thanks",
        Reply(text="Welcome."),
        conditions=RequestConditions(prompt_contains=["Thanks"]),
    )
    _send(user, chat, "Thanks")
    [later] = mock_llm.requests_in("thanks")
    assert _count(later, "Half") == 1
    assert _count(later, MENTION_STOPPED_NOTE) == 1

    # A regeneration runs the agent again for the same question.
    mock_llm.conversation(
        "again",
        Reply(
            text="The full review.",
            conditions=RequestConditions(prompt_contains=[REVIEWER_PROMPT]),
        ),
        Reply(text=""),
        conditions=RequestConditions(prompt_contains=["review this"]),
    )
    regenerated = _send(
        user, chat, f"@{reviewer.name} review this", (reviewer,), question.id
    )
    assert "The full review." in regenerated


def _wait_idle(user: DATestUser, chat: DATestChatSession) -> None:
    def processing() -> bool:
        response = client.get(
            f"{API_SERVER_URL}/chat/chat-session/{chat.id}/status",
            headers=user.headers,
            cookies=user.cookies,
        )
        response.raise_for_status()
        return bool(response.json()["is_processing"])

    Retrying(
        retry=retry_if_result(bool), stop=stop_before_delay(60), wait=wait_fixed(0.2)
    )(processing)
