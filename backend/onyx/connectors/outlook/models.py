"""Plain-data shapes the Outlook gateway returns.

The gateway hands these to the connector and the capability checks instead of
raw Graph JSON, so the field names Onyx depends on are spelled out once and a
schema change in Graph surfaces here rather than deep in a document builder.
"""

from datetime import datetime

from pydantic import BaseModel, ConfigDict

from onyx.connectors.models import ConnectorFailure, Document, HierarchyNode


class OutlookMailbox(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    address: str
    display_name: str | None = None
    aliases: tuple[str, ...] = ()


class OutlookMailboxPage(BaseModel):
    mailboxes: list[OutlookMailbox]
    next_link: str | None = None


class OutlookFolder(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    display_name: str
    parent_folder_id: str | None = None
    child_folder_count: int = 0
    is_search_folder: bool = False
    is_hidden: bool = False


class OutlookFolderPage(BaseModel):
    folders: list[OutlookFolder]
    next_link: str | None = None


class OutlookRecipient(BaseModel):
    model_config = ConfigDict(frozen=True)

    address: str
    name: str | None = None


class OutlookMessageIdentity(BaseModel):
    """What the delta listing and a conversation outline know of a message:
    where it sits, which thread it belongs to, and who it names."""

    id: str
    # The RFC 5322 Message-ID. The same in every mailbox a message was
    # delivered to, which the Graph id is not.
    internet_message_id: str | None = None
    conversation_id: str | None = None
    parent_folder_id: str | None = None
    received_at: datetime | None = None
    is_draft: bool = False
    sender: OutlookRecipient | None = None
    to_recipients: list[OutlookRecipient] = []
    cc_recipients: list[OutlookRecipient] = []

    @property
    def match_id(self) -> str:
        """The id a copy is matched by across mailboxes. A message without a
        Message-ID keeps its Graph id, so it never matches another copy."""
        return self.internet_message_id or self.id


class OutlookMessage(OutlookMessageIdentity):
    subject: str | None = None
    body_text: str = ""
    sent_at: datetime | None = None
    web_link: str | None = None
    has_attachments: bool = False


class OutlookAttachment(BaseModel):
    """One attachment record without its bytes, so the caller decides what
    to download."""

    id: str
    name: str
    size: int = 0
    is_inline: bool = False
    is_file: bool = False


class OutlookMessagePage(BaseModel):
    messages: list[OutlookMessage]
    next_link: str | None = None


class OutlookMessageChange(OutlookMessageIdentity):
    """One delta entry: a message that appeared in the folder, one that left
    it, or a read-state change that Graph reports whatever the change type."""

    removed: bool = False
    conversation_index: str | None = None


class OutlookDeltaPage(BaseModel):
    changes: list[OutlookMessageChange]
    next_link: str | None = None


EVENT_OCCURRENCE = "occurrence"


class OutlookEvent(BaseModel):
    id: str
    subject: str | None = None
    body_text: str = ""
    body_present: bool = True
    start_at: datetime | None = None
    end_at: datetime | None = None
    # The zone the event was scheduled in, a Windows name. The times above are
    # UTC, so a recurring 09:00 meeting keeps its local hour only through this.
    time_zone: str | None = None
    is_all_day: bool = False
    is_cancelled: bool = False
    sensitivity: str = "normal"
    event_type: str = "singleInstance"
    series_master_id: str | None = None
    organizer: OutlookRecipient | None = None
    attendees: list[OutlookRecipient] = []
    location: str | None = None
    web_link: str | None = None
    created_at: datetime | None = None
    last_modified_at: datetime | None = None
    recurrence: str | None = None


class OutlookEventPage(BaseModel):
    events: list[OutlookEvent]
    next_link: str | None = None


class MailboxCursor(BaseModel):
    """Where the walk stands in one mailbox."""

    mailbox: OutlookMailbox
    opened: bool = False
    finished: bool = False
    folders: list[OutlookFolder] = []
    excluded_folder_ids: list[str] = []
    current_folder: OutlookFolder | None = None
    delta_next_link: str | None = None
    folder_change_count: int = 0
    folder_unfiltered: bool = False
    listed: bool = False
    built: int = 0
    to_build: int = 0
    calendar_next_link: str | None = None
    calendar_done: bool = False
    seen_series_ids: set[str] = set()


class ThreadListing(BaseModel):
    """One message of one mailbox's copy of a thread, as a listing saw it."""

    key: str
    conversation_id: str
    message_id: str
    received_at: datetime | None = None
    is_root: bool = False
    sender: OutlookMailbox | None = None
    named: list[OutlookMailbox] = []


class DocumentPlan(BaseModel):
    """One document a mailbox's copy of a thread yields: which of the copy's
    messages it holds and who reads it."""

    document_id: str
    message_ids: list[str]
    readers: list[OutlookMailbox]


class MailboxStep(BaseModel):
    """What one unit of work in one mailbox produced: items to yield and
    listing rows for the connector to hold."""

    items: list[HierarchyNode | Document | ConnectorFailure] = []
    rows: list[ThreadListing] = []


class MailboxProblem(BaseModel):
    """Why a named mailbox cannot be indexed. ``status`` is Graph's refusal
    of its Inbox; None means no user has the address."""

    address: str
    status: int | None = None
    code: str | None = None

    def describe(self) -> str:
        return f"{self.address} ({self.code or 'no such user'})"


class GroupProblem(BaseModel):
    """A configured group that does not name exactly one Entra group."""

    identifier: str
    match_count: int

    def describe(self) -> str:
        """Why the identifier is unusable."""
        if self.match_count == 0:
            return f"No group matches {self.identifier}"
        return f"More than one group is named {self.identifier}"


class MailboxSample(BaseModel):
    """A mailbox that opened, and the name its rows give it: the address an
    admin typed, else "a sampled mailbox". Built from the gateway's models
    without validating them again."""

    mailbox: OutlookMailbox
    inbox: OutlookFolder
    name: str
