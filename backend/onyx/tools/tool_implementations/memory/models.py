"""The results of the past-chat tools (past_chat_tools.py)."""

from datetime import date, datetime
from uuid import UUID

from pydantic import BaseModel


class ConversationSearchHit(BaseModel):
    conversation_id: UUID
    title: str
    url: str
    date: date
    role: str
    excerpt: str
    # read_conversation opens the chat at this message.
    page_token: str


class ConversationSearchResults(BaseModel):
    results: list[ConversationSearchHit]


class RecentChat(BaseModel):
    conversation_id: UUID
    title: str
    url: str
    created_at: datetime
    updated_at: datetime


class RecentChats(BaseModel):
    chats: list[RecentChat]


class ConversationMessage(BaseModel):
    role: str
    sent_at: datetime
    text: str
    page_token: str


class ConversationPage(BaseModel):
    conversation_id: UUID
    title: str
    url: str
    messages: list[ConversationMessage]
    prev_page_token: str | None
    next_page_token: str | None


class PersonalContextMessage(BaseModel):
    author_role: str
    content: str


class PersonalContext(BaseModel):
    """The structured content of personal_context_search's CallToolResult."""

    error: str | None = None
    messages: list[PersonalContextMessage]
