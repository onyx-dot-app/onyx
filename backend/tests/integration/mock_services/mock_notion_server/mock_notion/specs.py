"""The request bodies of the mock's control routes, and its settings.

Each switch of ``MockSettings`` stands for a Notion behavior that nobody has
checked against a live workspace yet (the live checks of the personal index
Notion plan). Tests set the switch to cover each possible answer."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

AccessLevel = Literal["full", "edit", "comment", "view", "none"]
TokenBodyFormat = Literal["json", "form"]


def _all_token_body_formats() -> list[TokenBodyFormat]:
    return ["json", "form"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MockSettings(_Strict):
    # L2: a public connection reads a page only while its member can read it.
    connection_follows_member_access: bool = True
    # L3: each sign-in is its own connection. When False, every public
    # connection of the workspace reads the pages that any of them shares.
    connection_per_user: bool = True
    # L4: search returns the descendants of a shared page, not only the
    # shared pages themselves.
    search_returns_descendants: bool = True
    # Search hides an object for this many seconds after it is shared.
    search_lag_s: float = 0.0
    # Search never returns these object ids (Notion search is not complete).
    search_omit_ids: list[str] = Field(default_factory=list)
    # L6: GET /v1/blocks/{id} answers for a page id and a database id.
    blocks_endpoint_for_pages_and_databases: bool = True
    # L5: the token endpoint body formats that the mock accepts.
    token_body_formats: list[TokenBodyFormat] = Field(
        default_factory=_all_token_body_formats
    )
    # None: the token answer has no expires_in and tokens never expire.
    access_token_ttl_s: int | None = None
    # A refresh makes the old access token invalid.
    refresh_revokes_old_access_token: bool = True
    # Real 429s from token buckets. Off by default, so functional tests run
    # fast; rate-limit tests turn it on.
    rate_limits_enabled: bool = False
    # None: the workspace plan decides (free 3, business 10 per second).
    connection_rps: float | None = None
    connection_burst: int = Field(default=10, ge=1)
    # The limit that every connection of the workspace shares. None: none.
    workspace_rps: float | None = None
    workspace_burst: int = Field(default=50, ge=1)
    # Added to every /v1 answer.
    latency_ms: int = Field(default=0, ge=0)
    oauth_client_id: str = "mock-notion-client"
    oauth_client_secret: str = "mock-notion-secret"


class WorkspaceSpec(_Strict):
    id: str | None = None
    name: str = "Mock Workspace"
    plan: Literal["free", "business"] = "free"


class MemberSpec(_Strict):
    id: str
    email: str
    name: str = ""


class DataSourceSpec(_Strict):
    id: str | None = None
    name: str = ""


class DatabaseSpec(_Strict):
    id: str | None = None
    title: str
    # A page id, or None for the workspace.
    parent: str | None = None
    # Empty: one data source with the database's title.
    data_sources: list[DataSourceSpec] = Field(default_factory=list)
    access: dict[str, AccessLevel] = Field(default_factory=dict)
    in_trash: bool = False
    # A database with a page parent is inline in the page, unless it is a
    # full-page database (a sub-page that can have its own access).
    full_page: bool = False


class PageSpec(_Strict):
    id: str | None = None
    title: str
    # A page, database, data source or block id, or None for the workspace.
    # A database parent means its first data source (the page is a row).
    parent: str | None = None
    # One paragraph block for each string.
    text: list[str] = Field(default_factory=list)
    # Raw Notion blocks after the paragraphs. A block may hold "children"
    # (raw blocks too). Ids are made when missing.
    blocks: list[dict[str, Any]] = Field(default_factory=list)
    # Raw Notion page properties, next to the title property.
    properties: dict[str, Any] = Field(default_factory=dict)
    access: dict[str, AccessLevel] = Field(default_factory=dict)
    in_trash: bool = False
    # Epoch seconds. None: the load time.
    last_edited: int | None = None


class CorpusSpec(_Strict):
    workspace: WorkspaceSpec = Field(default_factory=WorkspaceSpec)
    members: list[MemberSpec] = Field(default_factory=list)
    databases: list[DatabaseSpec] = Field(default_factory=list)
    pages: list[PageSpec] = Field(default_factory=list)


class GenerateSpec(_Strict):
    """A corpus made from a seed. Every member gets ``access_level`` on every
    top-level page, and child objects inherit it."""

    seed: int = 0
    members: int = Field(default=2, ge=0)
    top_pages: int = Field(default=2, ge=0)
    depth: int = Field(default=2, ge=0)
    children_per_page: int = Field(default=2, ge=0)
    databases: int = Field(default=1, ge=0)
    rows_per_database: int = Field(default=3, ge=0)
    paragraphs_per_page: int = Field(default=2, ge=0)
    access_level: AccessLevel = "full"
    plan: Literal["free", "business"] = "free"


class LoadCorpusRequest(_Strict):
    corpus: CorpusSpec | None = None
    generate: GenerateSpec | None = None


class GrantRequest(_Strict):
    """What the page picker of the next sign-in shares."""

    member_id: str
    page_ids: list[str] = Field(default_factory=list)
    # The user clicks Cancel: the redirect carries error=access_denied.
    deny: bool = False


class ConnectionRequest(_Strict):
    kind: Literal["internal", "public"] = "public"
    member_id: str | None = None
    shared_ids: list[str] = Field(default_factory=list)
    # Set these to use known token strings (for example the personal index
    # fixture's user_token). Made when missing.
    access_token: str | None = None
    refresh_token: str | None = None
    # Share pages where the member has no full access (the picker would not).
    force: bool = False


class SharesRequest(_Strict):
    add: list[str] = Field(default_factory=list)
    remove: list[str] = Field(default_factory=list)
    force: bool = False


class MemberAccessRequest(_Strict):
    object_ids: list[str]
    # None removes the explicit entry, so the object inherits again.
    level: AccessLevel | None


class ObjectEditRequest(_Strict):
    title: str | None = None
    # Replaces the paragraph blocks of a page.
    text: list[str] | None = None
    in_trash: bool | None = None
    delete: bool = False
    # Move: a new parent id, or "workspace".
    move_to: str | None = None
    # Bump last_edited_time with no other change.
    touch: bool = False


class FaultRule(_Strict):
    # Match: every field that is set must match. None matches all.
    token: str | None = None
    member_id: str | None = None
    path_regex: str | None = None
    method: str | None = None
    # 200: no error, only the delay (a slow answer or a client timeout).
    status: int = 429
    code: str | None = None
    retry_after_s: int = Field(default=1, ge=0)
    delay_s: float = Field(default=0.0, ge=0)
    # How many calls the rule hits. None: until the faults are cleared.
    count: int | None = Field(default=1, ge=1)


class FaultsRequest(_Strict):
    rules: list[FaultRule]
