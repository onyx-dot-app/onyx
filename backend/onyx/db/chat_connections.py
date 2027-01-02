"""Each chat's connection state per app, kept in its connect cards' requests:
the `question_request` rows whose one question has a `connect` target
(`ToolQuestion.connect`).

An app is offered while its card is open: needed, or proactive when the
agent offered it unprompted. It is connected once the user answers Connect,
and declined once the user answers Not now. A new offer of an app ends the
app's open card as CANCELLED (superseded). Offers and answers take the
chat's lock (`lock_agent`), so a chat has at most one open card per app.

Each agent of the chat tells its model of a Connect answer once, with a step
input whose ID is the answer's `notice_id`. The chat's agent also tells its
model of an answer to the card of an agent that Onyx called, so that it can
call that agent again; it does not load the integration. When the chat's last response
ended without telling its model of an answer that came after it started,
the chat's next turn starts by itself (`follow_up_due`).
"""

from collections.abc import Sequence
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict
from sqlalchemy import (
    String,
    and_,
    cast,
    exists,
    false,
    func,
    or_,
    select,
    type_coerce,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session, aliased

from onyx.configs.constants import MessageType
from onyx.db.chat import agent_session_path, lock_agent
from onyx.db.enums import QuestionOutcome
from onyx.db.models import (
    ChatMessage,
    ChatResponseItem,
    ChatSession,
    QuestionRequest,
    ScheduledTaskRun,
)
from onyx.db.question_request import (
    BROWSER_SWITCH_ACCEPTED,
    HOLDS_RESPONSE,
    create_question_request__no_commit,
    resolve_question_requests__no_commit,
)
from onyx.tools.tool_implementations.question.models import (
    CONNECT_QUESTION_ID,
    CONNECTED_LABEL,
    NOT_CONNECTED_LABEL,
    ConnectTarget,
    ToolQuestion,
    ToolQuestionOption,
)

# The step input that tells a model of a Connect answer has this ID prefix,
# then the answer's request ID.
NOTICE_ID_PREFIX = "connection:"

_TARGET = QuestionRequest.questions[0]["connect"]
# A card that `offer_apps__no_commit` opened. Its target has every field;
# a connect request of a released build, which paused its response until
# the answer resumed it, lacks `proactive`, and no owner query counts it.
_OFFER = and_(~HOLDS_RESPONSE, _TARGET.has_key("proactive"))
_CONNECTED = and_(
    _OFFER,
    QuestionRequest.outcome == QuestionOutcome.ANSWERED,
    QuestionRequest.answers.contains([{"option_labels": [CONNECTED_LABEL]}]),
)


class ConnectOffer(BaseModel):
    """One connect card of a chat: its request, its app and how it ended."""

    model_config = ConfigDict(frozen=True)

    request_id: UUID
    target: ConnectTarget
    # None while the card is open.
    outcome: QuestionOutcome | None
    # The user answered Connect.
    connected: bool


class Connection(BaseModel):
    """A Connect answer: the user connected the card's integration."""

    model_config = ConfigDict(frozen=True)

    request_id: UUID
    integration_id: int
    name: str
    # The agent that Onyx called and that showed the card; None for a card
    # of the chat's agent.
    agent_id: int | None = None

    @property
    def notice_id(self) -> str:
        return f"{NOTICE_ID_PREFIX}{self.request_id}"


def list_offers(db_session: Session, chat_session_id: UUID) -> list[ConnectOffer]:
    """The chat's connect cards, of its root and its subagents, in the order
    they were offered."""
    return [
        ConnectOffer(
            request_id=request_id,
            target=ConnectTarget.model_validate(target),
            outcome=outcome,
            connected=connected,
        )
        for request_id, target, outcome, connected in db_session.execute(
            select(
                QuestionRequest.id,
                _TARGET,
                QuestionRequest.outcome,
                # An open card has no answers.
                func.coalesce(_CONNECTED, false()),
            )
            .where(QuestionRequest.chat_session_id == chat_session_id, _OFFER)
            .order_by(QuestionRequest.created_at, QuestionRequest.id)
        )
    ]


def offer_apps__no_commit(
    db_session: Session,
    *,
    chat_session_id: UUID,
    response_id: int,
    tool_call_id: str,
    targets: Sequence[ConnectTarget],
) -> tuple[dict[str, ToolQuestion], list[str]]:
    """Open a card on the response for each app of `targets`: the new cards
    by request ID, and the IDs of the cards that they supersede. Each new
    card supersedes the chat's open card of its app, which ends as
    CANCELLED. A new card stays needed (not proactive) when the card that it
    supersedes was needed."""
    lock_agent(db_session, str(chat_session_id))
    offered = {target.integration_id for target in targets}
    superseded = [
        offer
        for offer in list_offers(db_session, chat_session_id)
        if offer.outcome is None and offer.target.integration_id in offered
    ]
    resolve_question_requests__no_commit(
        db_session,
        QuestionOutcome.CANCELLED,
        question_request_ids=[offer.request_id for offer in superseded],
    )
    needed = {
        offer.target.integration_id
        for offer in superseded
        if not offer.target.proactive
    }
    cards: dict[str, ToolQuestion] = {}
    for target in targets:
        question = ToolQuestion(
            id=CONNECT_QUESTION_ID,
            header="Connect",
            question=f"Connect {target.name}?",
            options=[
                ToolQuestionOption(
                    label=CONNECTED_LABEL,
                    description=f"Use {target.name} in this chat.",
                ),
                ToolQuestionOption(
                    label=NOT_CONNECTED_LABEL, description="Continue without it."
                ),
            ],
            connect=target.model_copy(
                update={
                    "proactive": target.proactive
                    and target.integration_id not in needed
                }
            ),
        )
        request_id = uuid4()
        create_question_request__no_commit(
            db_session,
            question_request_id=request_id,
            chat_session_id=chat_session_id,
            chat_message_id=response_id,
            tool_call_id=tool_call_id,
            questions=[question.model_dump(mode="json")],
        )
        cards[str(request_id)] = question
    return cards, [str(offer.request_id) for offer in superseded]


def connections_since_previous_turn(
    db_session: Session, chat_session_id: UUID, response_id: int
) -> list[Connection]:
    """The chat's Connect answers since the response before `response_id`'s
    question started, oldest first: those that an agent of the response's
    turn can still have to tell its model of. All of them in the chat's
    first turn."""
    response = aliased(ChatMessage)
    question = aliased(ChatMessage)
    previous = aliased(ChatMessage)
    since = (
        select(previous.time_sent)
        .join(question, question.parent_message_id == previous.id)
        .join(response, response.parent_message_id == question.id)
        .where(response.id == response_id)
        .scalar_subquery()
    )
    return [
        Connection(
            request_id=request_id,
            integration_id=integration_id,
            name=name,
            agent_id=agent_id,
        )
        for request_id, integration_id, name, agent_id in db_session.execute(
            select(
                QuestionRequest.id,
                _TARGET["integration_id"].as_integer(),
                _TARGET["name"].astext,
                _TARGET["agent_id"].as_integer(),
            )
            .where(
                QuestionRequest.chat_session_id == chat_session_id,
                _CONNECTED,
                or_(since.is_(None), QuestionRequest.resolved_at > since),
            )
            .order_by(QuestionRequest.resolved_at, QuestionRequest.id)
        )
    ]


def card_agent_path(db_session: Session, request_id: UUID) -> str | None:
    """The path of the agent whose message showed card `request_id`, as
    `list_agents` shows it; None for a card of the chat's agent."""
    agent = db_session.scalar(
        select(ChatSession)
        .join(ChatMessage, ChatMessage.chat_session_id == ChatSession.id)
        .join(QuestionRequest, QuestionRequest.chat_message_id == ChatMessage.id)
        .where(QuestionRequest.id == request_id)
    )
    if agent is None or agent.spawned_by_message_id is None:
        return None
    return agent_session_path(db_session, agent)


def follow_up_due(db_session: Session, response_id: int) -> bool:
    """Whether the chat's next turn starts by itself after the response, the
    last one of the chat's selected branch, ended: a Connect answer came
    after the response started, and after a Stop of it, while the response's
    turn was the chat's latest (no root response of another turn started
    between them), and no step of a response of the chat told its model of
    it. The responses of a multi-model turn count as one turn, and a
    follow-up that told of the answer counts for each of them, so selecting
    another branch or another preferred response starts nothing. None is due
    while the chat's automation run waits for integrations that it recorded
    (`ScheduledTaskRun.missing_integration_ids`): the Connect answer that
    makes the last of them work resumes the run and clears the record."""
    response = aliased(ChatMessage)
    other = aliased(ChatMessage)
    teller = aliased(ChatMessage)
    return bool(
        db_session.scalar(
            select(
                exists().where(
                    response.id == response_id,
                    ChatSession.id == response.chat_session_id,
                    QuestionRequest.chat_session_id == response.chat_session_id,
                    or_(
                        _CONNECTED,
                        and_(
                            BROWSER_SWITCH_ACCEPTED,
                            QuestionRequest.chat_message_id == response.id,
                        ),
                    ),
                    QuestionRequest.resolved_at > response.time_sent,
                    ~exists().where(
                        ScheduledTaskRun.chat_session_id == response.chat_session_id,
                        ScheduledTaskRun.missing_integration_ids.is_not(None),
                    ),
                    or_(
                        ChatSession.queue_paused_at.is_(None),
                        QuestionRequest.resolved_at > ChatSession.queue_paused_at,
                    ),
                    ~exists().where(
                        other.chat_session_id == response.chat_session_id,
                        other.message_type == MessageType.ASSISTANT,
                        other.parent_message_id != response.parent_message_id,
                        other.time_sent > response.time_sent,
                        other.time_sent < QuestionRequest.resolved_at,
                    ),
                    ~exists().where(
                        teller.chat_session_id == response.chat_session_id,
                        ChatResponseItem.chat_message_id == teller.id,
                        type_coerce(ChatResponseItem.inputs, JSONB).contains(
                            func.jsonb_build_array(
                                func.jsonb_build_object(
                                    "id",
                                    NOTICE_ID_PREFIX + cast(QuestionRequest.id, String),
                                )
                            )
                        ),
                    ),
                )
            )
        )
    )


def unmet_needs(db_session: Session, chat_session_id: UUID) -> list[ConnectTarget]:
    """The apps that the chat's agents offered because the task needs them
    and that the user did not connect, in the order they were offered: for
    each app, its latest card that no new offer superseded, when that card
    is needed (not proactive) and open or answered Not now."""
    latest: dict[int, ConnectOffer] = {}
    for offer in list_offers(db_session, chat_session_id):
        if offer.outcome is not QuestionOutcome.CANCELLED:
            latest[offer.target.integration_id] = offer
    return [
        offer.target
        for offer in latest.values()
        if not offer.target.proactive and not offer.connected
    ]
