"""Development-only presentation for seeded chats. No tool is executed."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from onyx.auth.permissions import request_token_allows, require_permission
from onyx.configs.constants import MessageType
from onyx.context.search.models import SavedSearchDoc
from onyx.db.engine.sql_engine import get_session
from onyx.db.enums import Permission
from onyx.db.models import User
from onyx.db.seeding.chat_history_seeding import (
    LOCAL_SEEDING,
    answer_time,
    dev_chat_history,
    dev_chat_status,
    examples_by_id,
)
from onyx.db.seeding.models import (
    DemoCommand,
    SeedState,
    Turn,
    WorkspaceSeedRequest,
    WorkspaceSeedState,
)
from onyx.db.seeding.workspace import (
    change_workspace,
    require_demo_user,
    workspace_status,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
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
if LOCAL_SEEDING:
    from onyx.server.query_and_chat.dev_integrations import (
        router as integrations_router,
    )

    router.include_router(integrations_router)


@router.get("/workspace")
def get_workspace(
    user: User = Depends(require_permission(Permission.WRITE_CHAT)),
    db_session: Session = Depends(get_session),
) -> WorkspaceSeedState:
    return workspace_status(db_session, user)


@router.post("/workspace")
def update_workspace(
    request: WorkspaceSeedRequest | DemoCommand,
    user: User = Depends(require_permission(Permission.WRITE_CHAT)),
    db_session: Session = Depends(get_session),
) -> WorkspaceSeedState:
    if (
        isinstance(request, WorkspaceSeedRequest)
        and "revision" not in request.model_fields_set
    ):
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "Include the workspace revision from the panel.",
        )
    try:
        return change_workspace(
            db_session,
            user,
            request,
            allowed={p for p in Permission if request_token_allows(p)},
        )
    except ValueError as exc:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, str(exc)) from exc


@router.get("/chats")
def chat_seed_status(
    user: User = Depends(require_permission(Permission.WRITE_CHAT)),
    db_session: Session = Depends(get_session),
) -> SeedState:
    require_demo_user(user)
    return dev_chat_status(db_session, user.id)


@router.post("/chats/{action}")
def change_chat_seed(
    action: Literal["seed", "clear"],
    user: User = Depends(require_permission(Permission.WRITE_CHAT)),
    db_session: Session = Depends(get_session),
) -> SeedState:
    require_demo_user(user)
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
    created: datetime,
    user_id: UUID,
    details: list[ChatMessageDetail],
    packets: list[list[Packet]],
) -> None:
    example = examples_by_id(user_id).get(session_id)
    if not example:
        return
    # Siblings share a timestamp. A page can omit their parent or earlier turns.
    turns = {
        (answer_time(created, i), model): (turn, text)
        for i, turn in enumerate(example.turns())
        for model, text in (("Model A", turn.answer), ("Model B", turn.alternative))
        if text is not None
    }
    answers = [m for m in details if m.message_type == MessageType.ASSISTANT]
    for index, message in enumerate(answers):
        match = turns.get((message.time_sent, message.model_display_name or ""))
        if match is None or message.message != match[1]:
            continue
        turn, _ = match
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
