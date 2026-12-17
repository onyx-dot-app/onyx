"""Development-only presentation for seeded chats. No tool is executed."""

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from onyx.auth.permissions import require_permission
from onyx.configs.constants import MessageType
from onyx.context.search.models import SavedSearchDoc
from onyx.db.engine.sql_engine import get_session
from onyx.db.enums import Permission
from onyx.db.models import User
from onyx.db.seeding.chat_history_seeding import (
    SeedState,
    Turn,
    dev_chat_history,
    examples_by_id,
)
from onyx.server.query_and_chat.models import ChatMessageDetail
from onyx.server.query_and_chat.placement import Placement
from onyx.server.query_and_chat.session_loading import (
    create_citation_packets,
    create_message_packets,
)
from onyx.server.query_and_chat.streaming_models import (
    CitationInfo,
    OverallStop,
    Packet,
    SearchToolDocumentsDelta,
)

router = APIRouter(prefix="/dev", include_in_schema=False)


@router.get("/chats")
def chat_seed_status(
    user: User = Depends(require_permission(Permission.WRITE_CHAT)),
    db_session: Session = Depends(get_session),
) -> SeedState:
    return dev_chat_history(db_session, user.id, "status")


@router.post("/chats/{action}")
def change_chat_seed(
    action: Literal["seed", "clear"],
    user: User = Depends(require_permission(Permission.WRITE_CHAT)),
    db_session: Session = Depends(get_session),
) -> SeedState:
    return dev_chat_history(db_session, user.id, action)


def example_packets(turn: Turn, text: str) -> list[Packet]:
    packets = [
        Packet.model_validate({"placement": {"turn_index": i}, "obj": obj})
        for i, step in enumerate(turn.steps)
        for obj in step
    ]
    docs = [
        doc
        for packet in packets
        if isinstance(packet.obj, SearchToolDocumentsDelta)
        for doc in packet.obj.documents
    ]
    index = len(turn.steps)
    if text:
        packets.extend(create_message_packets(text, docs, index))
        index += 1
    if docs:
        packets.extend(
            create_citation_packets(
                [
                    CitationInfo(citation_number=i, document_id=doc.document_id)
                    for i, doc in enumerate(docs, 1)
                ],
                index,
            )
        )
        index += 1
    packets.append(
        Packet(
            placement=Placement(turn_index=index),
            obj=OverallStop(stop_reason=turn.stop if text == turn.answer else None),
        )
    )
    return packets


def add_example_steps(
    session_id: UUID,
    user_id: UUID,
    details: list[ChatMessageDetail],
    packets: list[list[Packet]],
) -> None:
    example = examples_by_id(user_id).get(session_id)
    if not example:
        return
    # A history page can start in the middle of a long conversation.
    turns = {
        text: turn
        for turn in example.turns()
        for text in (turn.answer, turn.alternative)
        if text is not None
    }
    answers = [m for m in details if m.message_type == MessageType.ASSISTANT]
    for index, message in enumerate(answers):
        turn = turns.get(message.message)
        if turn is None or message.model_display_name not in ("Model A", "Model B"):
            continue
        packets[index] = example_packets(turn, message.message)
        docs = [
            SavedSearchDoc.from_search_doc(doc)
            for p in packets[index]
            if isinstance(p.obj, SearchToolDocumentsDelta)
            for doc in p.obj.documents
        ]
        if docs:
            message.context_docs = docs
            message.citations = {i: doc.document_id for i, doc in enumerate(docs, 1)}
