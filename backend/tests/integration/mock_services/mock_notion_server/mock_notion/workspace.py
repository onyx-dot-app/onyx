"""The state of the mock Notion workspace: objects, member access,
connections and tokens, and the rules that decide what a connection reads."""

import random
import secrets
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal

from .specs import (
    AccessLevel,
    CorpusSpec,
    DatabaseSpec,
    DataSourceSpec,
    GenerateSpec,
    MemberSpec,
    MockSettings,
    PageSpec,
    WorkspaceSpec,
)

ObjectKind = Literal["page", "database", "data_source", "block"]
ConnectionKind = Literal["internal", "public"]

_PLAN_RPS = {"free": 3.0, "business": 10.0}


class MockError(Exception):
    """An answer in Notion's error shape."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        retry_after_s: int | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.retry_after_s = retry_after_s


def normalize_id(raw: str) -> str:
    """A dashed lower-case UUID, as Notion returns ids. Notion accepts ids
    with or without dashes."""
    hex_id = raw.replace("-", "").lower()
    if len(hex_id) != 32:
        return raw
    return str(uuid.UUID(hex_id))


def iso(epoch_s: int) -> str:
    """Notion's timestamp format, whole seconds (the connector reads
    ``.000Z``)."""
    return (
        datetime.fromtimestamp(epoch_s, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
        + ".000Z"
    )


def rich_text(content: str) -> list[dict[str, Any]]:
    return [
        {
            "type": "text",
            "text": {"content": content, "link": None},
            "annotations": {
                "bold": False,
                "italic": False,
                "strikethrough": False,
                "underline": False,
                "code": False,
                "color": "default",
            },
            "plain_text": content,
            "href": None,
        }
    ]


@dataclass
class NotionObject:
    id: str
    kind: ObjectKind
    # None: the workspace.
    parent_id: str | None
    title: str
    created: int
    edited: int
    in_trash: bool = False
    access: dict[str, AccessLevel] = field(default_factory=dict)
    # Block children, in order: block ids, child page ids and child database
    # ids (a child page's block id is the page id, as in Notion).
    children: list[str] = field(default_factory=list)
    # A block's type and type object, for kind "block".
    block_type: str = ""
    block_body: dict[str, Any] = field(default_factory=dict)
    properties: dict[str, Any] = field(default_factory=dict)
    # A database's data source ids.
    data_source_ids: list[str] = field(default_factory=list)
    # A database that is a full page, not inline in its parent page.
    full_page: bool = False


@dataclass
class TokenBucket:
    rate: float
    capacity: float
    tokens: float
    updated: float

    def take(self, now: float) -> float:
        """Takes one request. Returns 0, or the seconds until one fits."""
        self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.rate)
        self.updated = now
        if self.tokens >= 1:
            self.tokens -= 1
            return 0.0
        return (1 - self.tokens) / self.rate


@dataclass
class Connection:
    id: str
    kind: ConnectionKind
    member_id: str | None
    access_token: str
    refresh_token: str | None
    # Shared root id -> the time it was shared (epoch seconds, float).
    shared: dict[str, float] = field(default_factory=dict)
    revoked: bool = False
    expires_at: float | None = None
    bucket: TokenBucket | None = None


def _new_token(prefix: str) -> str:
    return f"{prefix}_{secrets.token_urlsafe(24)}"


class Workspace:
    def __init__(self, settings: MockSettings) -> None:
        self.settings = settings
        self.load(CorpusSpec())

    # ------------------------------------------------------------------ load

    def load(self, corpus: CorpusSpec) -> None:
        """Replaces the corpus. Connections, codes and grants go too."""
        workspace: WorkspaceSpec = corpus.workspace
        self.id = normalize_id(workspace.id or str(uuid.uuid4()))
        self.name = workspace.name
        self.plan = workspace.plan
        self.members: dict[str, MemberSpec] = {m.id: m for m in corpus.members}
        self.objects: dict[str, NotionObject] = {}
        self.connections: dict[str, Connection] = {}
        # Every access token ever issued -> connection id (stats and controls
        # find a connection by an old token too).
        self.issued_tokens: dict[str, str] = {}
        self.refresh_tokens: dict[str, str] = {}
        self.codes: dict[str, tuple[str, list[str], str | None]] = {}
        self.pending_grants: list[tuple[str, list[str], bool]] = []
        # Old access tokens that stay valid after a refresh
        # (refresh_revokes_old_access_token off), by connection id.
        self.extra_live_tokens: dict[str, set[str]] = {}
        self.workspace_bucket: TokenBucket | None = None
        now = int(time.time())

        for db in corpus.databases:
            self._add_database(db, now)
        page_specs = [
            (spec, normalize_id(spec.id or str(uuid.uuid4()))) for spec in corpus.pages
        ]
        for spec, page_id in page_specs:
            self.objects[page_id] = NotionObject(
                id=page_id,
                kind="page",
                parent_id=None,
                title=spec.title,
                created=spec.last_edited or now,
                edited=spec.last_edited or now,
                in_trash=spec.in_trash,
                access=dict(spec.access),
                properties=dict(spec.properties),
            )
        for spec, page_id in page_specs:
            for index, text in enumerate(spec.text):
                block_id = str(uuid.uuid5(uuid.UUID(page_id), f"text-{index}"))
                self._add_block(
                    page_id, "paragraph", {"rich_text": rich_text(text)}, now, block_id
                )
            for raw in spec.blocks:
                self._add_raw_block(page_id, raw, now)
        # Parents after every block exists: a page can sit in another page's
        # toggle or column.
        for spec, page_id in page_specs:
            self.objects[page_id].parent_id = self._resolve_parent(spec.parent)
        for db_spec in corpus.databases:
            db_id = normalize_id(db_spec.id) if db_spec.id else None
            if db_id is not None and db_spec.parent is not None:
                self.objects[db_id].parent_id = self._resolve_parent(db_spec.parent)
        # Child page and child database blocks, in load order.
        for obj in list(self.objects.values()):
            if obj.kind in ("page", "database"):
                self._link_child_block(obj)

    def _add_database(self, spec: DatabaseSpec, now: int) -> None:
        db_id = normalize_id(spec.id or str(uuid.uuid4()))
        sources = spec.data_sources or [DataSourceSpec(name=spec.title)]
        db = NotionObject(
            id=db_id,
            kind="database",
            parent_id=None,
            title=spec.title,
            created=now,
            edited=now,
            in_trash=spec.in_trash,
            access=dict(spec.access),
            full_page=spec.full_page,
        )
        self.objects[db_id] = db
        for index, source in enumerate(sources):
            ds_id = normalize_id(
                source.id or str(uuid.uuid5(uuid.UUID(db_id), f"data-source-{index}"))
            )
            self.objects[ds_id] = NotionObject(
                id=ds_id,
                kind="data_source",
                parent_id=db_id,
                title=source.name or spec.title,
                created=now,
                edited=now,
            )
            db.data_source_ids.append(ds_id)

    def _resolve_parent(self, parent: str | None) -> str | None:
        if parent is None or parent == "workspace":
            return None
        parent_id = normalize_id(parent)
        target = self.objects.get(parent_id)
        if target is None:
            raise MockError(400, "validation_error", f"Unknown parent {parent}.")
        if target.kind == "database":
            # A page under a database is a row of its first data source.
            return target.data_source_ids[0]
        return parent_id

    def _add_block(
        self,
        parent_id: str,
        block_type: str,
        body: dict[str, Any],
        now: int,
        block_id: str | None = None,
    ) -> str:
        new_id = normalize_id(block_id or str(uuid.uuid4()))
        self.objects[new_id] = NotionObject(
            id=new_id,
            kind="block",
            parent_id=parent_id,
            title="",
            created=now,
            edited=now,
            block_type=block_type,
            block_body=body,
        )
        self.objects[parent_id].children.append(new_id)
        return new_id

    def _add_raw_block(self, parent_id: str, raw: dict[str, Any], now: int) -> None:
        block_type = str(raw["type"])
        body = dict(raw.get(block_type) or {})
        block_id = self._add_block(parent_id, block_type, body, now, raw.get("id"))
        for child in raw.get("children") or []:
            self._add_raw_block(block_id, child, now)

    def _link_child_block(self, obj: NotionObject) -> None:
        """A page or database under a page or block shows as a child block."""
        if obj.parent_id is None:
            return
        parent = self.objects.get(obj.parent_id)
        if parent is None or parent.kind not in ("page", "block"):
            return
        if obj.id not in parent.children:
            parent.children.append(obj.id)

    def generate(self, spec: GenerateSpec) -> CorpusSpec:
        rng = random.Random(spec.seed)

        def new_id() -> str:
            return str(uuid.UUID(int=rng.getrandbits(128), version=4))

        members = [
            MemberSpec(
                id=f"member-{i}", email=f"member{i}@example.com", name=f"Member {i}"
            )
            for i in range(spec.members)
        ]
        pages: list[PageSpec] = []
        databases: list[DatabaseSpec] = []
        all_pages: list[str] = []

        def add_tree(parent: str | None, depth: int, label: str) -> str:
            page_id = new_id()
            pages.append(
                PageSpec(
                    id=page_id,
                    title=f"Page {label}",
                    parent=parent,
                    text=[
                        f"Text {p} of page {label}."
                        for p in range(spec.paragraphs_per_page)
                    ],
                    access=(
                        {m.id: spec.access_level for m in members}
                        if parent is None
                        else {}
                    ),
                )
            )
            all_pages.append(page_id)
            if depth > 0:
                for child in range(spec.children_per_page):
                    add_tree(page_id, depth - 1, f"{label}.{child}")
            return page_id

        for top in range(spec.top_pages):
            add_tree(None, spec.depth, str(top))
        for index in range(spec.databases):
            db_id = new_id()
            databases.append(
                DatabaseSpec(
                    id=db_id,
                    title=f"Database {index}",
                    parent=all_pages[index % len(all_pages)] if all_pages else None,
                    access=(
                        {} if all_pages else {m.id: spec.access_level for m in members}
                    ),
                )
            )
            pages.extend(
                PageSpec(
                    id=new_id(),
                    title=f"Row {index}.{row}",
                    parent=db_id,
                    properties={
                        "Status": {
                            "id": "status",
                            "type": "rich_text",
                            "rich_text": rich_text(f"Status {row}"),
                        }
                    },
                )
                for row in range(spec.rows_per_database)
            )
        return CorpusSpec(
            workspace=WorkspaceSpec(
                id=new_id(), name=f"Generated {spec.seed}", plan=spec.plan
            ),
            members=members,
            databases=databases,
            pages=pages,
        )

    # ------------------------------------------------------------ hierarchy

    def get(self, object_id: str) -> NotionObject | None:
        return self.objects.get(normalize_id(object_id))

    def ancestors(self, obj: NotionObject) -> Iterator[NotionObject]:
        """The object, then each parent up to the workspace."""
        current: NotionObject | None = obj
        seen: set[str] = set()
        while current is not None and current.id not in seen:
            seen.add(current.id)
            yield current
            current = (
                self.objects.get(current.parent_id)
                if current.parent_id is not None
                else None
            )

    def containing_page(self, obj: NotionObject) -> NotionObject | None:
        for item in self.ancestors(obj):
            if item.kind in ("page", "database"):
                return item
        return None

    def member_level(self, member_id: str, obj: NotionObject) -> AccessLevel:
        for item in self.ancestors(obj):
            level = item.access.get(member_id)
            if level is not None:
                return level
        return "none"

    def descendants(self, obj: NotionObject) -> list[NotionObject]:
        result: list[NotionObject] = []
        stack = [obj]
        while stack:
            item = stack.pop()
            result.append(item)
            stack.extend(
                child for child in self.objects.values() if child.parent_id == item.id
            )
        return result

    # ------------------------------------------------------------ visibility

    def _roots_for(self, conn: Connection) -> dict[str, float]:
        if conn.kind == "public" and not self.settings.connection_per_user:
            roots: dict[str, float] = {}
            for other in self.connections.values():
                if other.kind != "public" or other.revoked:
                    continue
                for root, shared_at in other.shared.items():
                    roots[root] = min(shared_at, roots.get(root, shared_at))
            return roots
        return conn.shared

    def shared_root(self, conn: Connection, obj: NotionObject) -> str | None:
        """The shared root that gives ``conn`` the object, or None when the
        connection cannot read it."""
        roots = self._roots_for(conn)
        covering = next(
            (item.id for item in self.ancestors(obj) if item.id in roots), None
        )
        if covering is None:
            return None
        # With one bot for the workspace (connection_per_user off), no single
        # member's access applies.
        if (
            conn.kind == "public"
            and conn.member_id is not None
            and self.settings.connection_per_user
            and self.settings.connection_follows_member_access
            and self.member_level(conn.member_id, obj) == "none"
        ):
            return None
        return covering

    def can_read(self, conn: Connection, obj: NotionObject) -> bool:
        return self.shared_root(conn, obj) is not None

    def shared_at(self, conn: Connection, root_id: str) -> float:
        return self._roots_for(conn).get(root_id, 0.0)

    # ----------------------------------------------------------- connections

    def connection_for_token(self, token: str) -> Connection | None:
        """The connection of any token it ever had (controls and stats)."""
        connection_id = self.issued_tokens.get(token)
        if connection_id is None:
            return None
        return self.connections.get(connection_id)

    def authenticate(self, token: str) -> Connection:
        conn = self.connection_for_token(token)
        if conn is None or not self.is_live_token(conn, token) or conn.revoked:
            raise MockError(401, "unauthorized", "API token is invalid.")
        if conn.expires_at is not None and time.time() >= conn.expires_at:
            raise MockError(401, "unauthorized", "API token is invalid.")
        return conn

    def check_share(self, member_id: str, object_ids: list[str]) -> list[str]:
        """The page picker shows only objects where the member has full
        access. Returns the normalized ids."""
        result: list[str] = []
        for raw in object_ids:
            obj = self.get(raw)
            if obj is None or obj.kind not in ("page", "database"):
                raise MockError(
                    400, "validation_error", f"{raw} is not a page or database."
                )
            if self.member_level(member_id, obj) != "full":
                raise MockError(
                    400,
                    "validation_error",
                    f"Member {member_id} has no full access to {raw}, so the picker does not show it.",
                )
            result.append(obj.id)
        return result

    def _ids(self, object_ids: list[str]) -> list[str]:
        result: list[str] = []
        for raw in object_ids:
            obj = self.get(raw)
            if obj is None:
                raise MockError(400, "validation_error", f"Unknown object {raw}.")
            result.append(obj.id)
        return result

    def create_connection(
        self,
        kind: ConnectionKind,
        member_id: str | None,
        shared_ids: list[str],
        *,
        access_token: str | None = None,
        refresh_token: str | None = None,
        force: bool = False,
    ) -> Connection:
        if kind == "public":
            if member_id is None or member_id not in self.members:
                raise MockError(
                    400,
                    "validation_error",
                    "A public connection needs a known member_id.",
                )
            ids = (
                self._ids(shared_ids)
                if force
                else self.check_share(member_id, shared_ids)
            )
        else:
            ids = self._ids(shared_ids)
        now = time.time()
        if kind == "public" and self.settings.connection_per_user:
            existing = self.public_connection_of(member_id)
            if existing is not None:
                self._retire(existing)
        conn = Connection(
            id=str(uuid.uuid4()),
            kind=kind,
            member_id=member_id,
            access_token=access_token or _new_token("ntn"),
            refresh_token=(
                (refresh_token or _new_token("nrt"))
                if kind == "public"
                else refresh_token
            ),
            shared=dict.fromkeys(ids, now),
        )
        self._set_expiry(conn)
        self.connections[conn.id] = conn
        self.issued_tokens[conn.access_token] = conn.id
        if conn.refresh_token is not None:
            self.refresh_tokens[conn.refresh_token] = conn.id
        return conn

    def _retire(self, conn: Connection) -> None:
        del self.connections[conn.id]
        if conn.refresh_token is not None:
            self.refresh_tokens.pop(conn.refresh_token, None)

    def public_connection_of(self, member_id: str | None) -> Connection | None:
        return next(
            (
                conn
                for conn in self.connections.values()
                if conn.kind == "public" and conn.member_id == member_id
            ),
            None,
        )

    def _set_expiry(self, conn: Connection) -> None:
        ttl = self.settings.access_token_ttl_s
        conn.expires_at = time.time() + ttl if ttl is not None else None

    def rotate(self, conn: Connection, *, revoke_old_access: bool) -> None:
        if conn.refresh_token is not None:
            self.refresh_tokens.pop(conn.refresh_token, None)
        old_access = conn.access_token
        conn.access_token = _new_token("ntn")
        conn.refresh_token = _new_token("nrt")
        self.issued_tokens[conn.access_token] = conn.id
        self.refresh_tokens[conn.refresh_token] = conn.id
        if not revoke_old_access:
            # The old token stays valid: keep it as a second live token.
            self.issued_tokens[old_access] = conn.id
            self.extra_live_tokens.setdefault(conn.id, set()).add(old_access)
        self._set_expiry(conn)

    def is_live_token(self, conn: Connection, token: str) -> bool:
        return token == conn.access_token or token in self.extra_live_tokens.get(
            conn.id, set()
        )

    def update_shares(
        self, conn: Connection, add: list[str], remove: list[str], force: bool
    ) -> None:
        if conn.kind == "public" and not force:
            add_ids = self.check_share(conn.member_id or "", add)
        else:
            add_ids = self._ids(add)
        now = time.time()
        for object_id in add_ids:
            conn.shared.setdefault(object_id, now)
        for object_id in self._ids(remove):
            conn.shared.pop(object_id, None)

    def connection_rps(self) -> float:
        return self.settings.connection_rps or _PLAN_RPS[self.plan]

    # ---------------------------------------------------------------- edits

    def touch(self, obj: NotionObject) -> None:
        obj.edited = max(int(time.time()), obj.edited + 1)

    def set_text(self, page: NotionObject, texts: list[str]) -> None:
        paragraph_ids = [
            child
            for child in page.children
            if (block := self.objects.get(child)) is not None
            and block.kind == "block"
            and block.block_type == "paragraph"
        ]
        for block_id in paragraph_ids:
            page.children.remove(block_id)
            del self.objects[block_id]
        now = int(time.time())
        insert_at = 0
        for text in texts:
            block_id = self._add_block(
                page.id, "paragraph", {"rich_text": rich_text(text)}, now
            )
            page.children.remove(block_id)
            page.children.insert(insert_at, block_id)
            insert_at += 1

    def delete(self, obj: NotionObject) -> None:
        for item in self.descendants(obj):
            self.objects.pop(item.id, None)
        if obj.parent_id is not None and obj.parent_id in self.objects:
            parent = self.objects[obj.parent_id]
            if obj.id in parent.children:
                parent.children.remove(obj.id)

    def move(self, obj: NotionObject, move_to: str) -> None:
        if obj.parent_id is not None and obj.parent_id in self.objects:
            old_parent = self.objects[obj.parent_id]
            if obj.id in old_parent.children:
                old_parent.children.remove(obj.id)
        obj.parent_id = self._resolve_parent(move_to)
        self._link_child_block(obj)
