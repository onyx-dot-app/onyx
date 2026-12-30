"""The Notion REST API of the mock: JSON shapes and the read rules. Each
method takes the calling connection and raises MockError for an error
answer."""

import base64
from typing import Any

from .workspace import (
    Connection,
    MockError,
    NotionObject,
    Workspace,
    iso,
    normalize_id,
    rich_text,
)

MAX_PAGE_SIZE = 100


def _url(object_id: str) -> str:
    return f"https://www.notion.so/{object_id.replace('-', '')}"


def _not_found(object_id: str) -> MockError:
    return MockError(
        404,
        "object_not_found",
        f"Could not find object with ID: {object_id}. Make sure the relevant "
        "pages and databases are shared with your integration.",
    )


def _encode_cursor(offset: int) -> str:
    return base64.urlsafe_b64encode(f"offset:{offset}".encode()).decode()


def _decode_cursor(cursor: str | None) -> int:
    if not cursor:
        return 0
    try:
        text = base64.urlsafe_b64decode(cursor.encode()).decode()
        prefix, value = text.split(":", 1)
        if prefix != "offset":
            raise ValueError(prefix)
        return int(value)
    except (ValueError, UnicodeDecodeError) as error:
        raise MockError(
            400, "validation_error", f"start_cursor is not valid: {cursor}"
        ) from error


def _page_size(value: Any) -> int:
    if value is None:
        return MAX_PAGE_SIZE
    try:
        size = int(value)
    except (TypeError, ValueError) as error:
        raise MockError(
            400, "validation_error", "page_size must be a number."
        ) from error
    if size < 1 or size > MAX_PAGE_SIZE:
        raise MockError(400, "validation_error", "page_size must be 1 to 100.")
    return size


def _paginate(
    items: list[dict[str, Any]], cursor: str | None, page_size: Any, list_type: str
) -> dict[str, Any]:
    offset = _decode_cursor(cursor)
    size = _page_size(page_size)
    page = items[offset : offset + size]
    has_more = offset + size < len(items)
    return {
        "object": "list",
        "results": page,
        "next_cursor": _encode_cursor(offset + size) if has_more else None,
        "has_more": has_more,
        "type": list_type,
        list_type: {},
    }


class NotionApi:
    def __init__(self, workspace: Workspace) -> None:
        self.ws = workspace

    # --------------------------------------------------------------- shapes

    def parent_json(self, obj: NotionObject) -> dict[str, Any]:
        if obj.parent_id is None:
            return {"type": "workspace", "workspace": True}
        parent = self.ws.objects.get(obj.parent_id)
        if parent is None:
            return {"type": "workspace", "workspace": True}
        if parent.kind == "page":
            return {"type": "page_id", "page_id": parent.id}
        if parent.kind == "database":
            return {"type": "database_id", "database_id": parent.id}
        if parent.kind == "data_source":
            return {
                "type": "data_source_id",
                "data_source_id": parent.id,
                "database_id": parent.parent_id,
            }
        return {"type": "block_id", "block_id": parent.id}

    def _common(self, obj: NotionObject, object_type: str) -> dict[str, Any]:
        return {
            "object": object_type,
            "id": obj.id,
            "created_time": iso(obj.created),
            "last_edited_time": iso(obj.edited),
            "created_by": {"object": "user", "id": "mock-user"},
            "last_edited_by": {"object": "user", "id": "mock-user"},
            "parent": self.parent_json(obj),
            "in_trash": obj.in_trash,
            "archived": obj.in_trash,
        }

    def page_json(self, page: NotionObject) -> dict[str, Any]:
        is_row = (
            page.parent_id is not None
            and (parent := self.ws.objects.get(page.parent_id)) is not None
            and parent.kind == "data_source"
        )
        title_key = "Name" if is_row else "title"
        properties: dict[str, Any] = {
            title_key: {"id": "title", "type": "title", "title": rich_text(page.title)}
        }
        properties.update(page.properties)
        return {
            **self._common(page, "page"),
            "is_locked": False,
            "icon": None,
            "cover": None,
            "properties": properties,
            "url": _url(page.id),
            "public_url": None,
        }

    def database_json(self, db: NotionObject) -> dict[str, Any]:
        return {
            **self._common(db, "database"),
            "title": rich_text(db.title),
            "description": [],
            "is_inline": db.parent_id is not None and not db.full_page,
            "data_sources": [
                {"id": ds_id, "name": self.ws.objects[ds_id].title}
                for ds_id in db.data_source_ids
                if ds_id in self.ws.objects
            ],
            "icon": None,
            "cover": None,
            "url": _url(db.id),
            "public_url": None,
        }

    def data_source_json(self, ds: NotionObject) -> dict[str, Any]:
        db = self.ws.objects.get(ds.parent_id or "")
        return {
            **self._common(ds, "data_source"),
            "title": rich_text(ds.title),
            "database_parent": self.parent_json(db) if db is not None else None,
            "properties": {
                "Name": {"id": "title", "name": "Name", "type": "title", "title": {}}
            },
            "url": _url(ds.id),
        }

    def block_json(self, obj: NotionObject) -> dict[str, Any]:
        if obj.kind == "page":
            block_type, body = "child_page", {"title": obj.title}
        elif obj.kind == "database":
            block_type, body = "child_database", {"title": obj.title}
        else:
            block_type, body = obj.block_type, obj.block_body
        has_children = obj.kind in ("page", "block") and bool(self._live_children(obj))
        return {
            **self._common(obj, "block"),
            "has_children": has_children,
            "type": block_type,
            block_type: body,
        }

    def _live_children(self, obj: NotionObject) -> list[NotionObject]:
        children: list[NotionObject] = []
        for child_id in obj.children:
            child = self.ws.objects.get(child_id)
            if child is not None and not child.in_trash:
                children.append(child)
        return children

    # ---------------------------------------------------------------- reads

    def _readable(self, conn: Connection, object_id: str) -> NotionObject:
        obj = self.ws.get(object_id)
        if obj is None or not self.ws.can_read(conn, obj):
            raise _not_found(normalize_id(object_id))
        return obj

    def users_me(self, conn: Connection) -> dict[str, Any]:
        if conn.kind == "internal":
            owner: dict[str, Any] = {"type": "workspace", "workspace": True}
        else:
            member = self.ws.members.get(conn.member_id or "")
            owner = {
                "type": "user",
                "user": {
                    "object": "user",
                    "id": conn.member_id,
                    "type": "person",
                    "name": member.name if member else "",
                    "person": {"email": member.email if member else None},
                },
            }
        return {
            "object": "user",
            "id": conn.id,
            "type": "bot",
            "name": "Onyx",
            "bot": {
                "owner": owner,
                "workspace_id": self.ws.id,
                "workspace_name": self.ws.name,
                "workspace_limits": {"max_file_upload_size_in_bytes": 5_242_880},
            },
        }

    def list_users(self, cursor: str | None, page_size: Any) -> dict[str, Any]:
        users = [
            {
                "object": "user",
                "id": member.id,
                "type": "person",
                "name": member.name,
                "person": {"email": member.email},
            }
            for member in self.ws.members.values()
        ]
        return _paginate(users, cursor, page_size, "user")

    def get_page(self, conn: Connection, page_id: str) -> dict[str, Any]:
        obj = self._readable(conn, page_id)
        if obj.kind != "page":
            # A database id: Notion answers 404 on the pages endpoint.
            raise _not_found(obj.id)
        return self.page_json(obj)

    def get_database(self, conn: Connection, database_id: str) -> dict[str, Any]:
        obj = self._readable(conn, database_id)
        if obj.kind != "database":
            raise _not_found(obj.id)
        return self.database_json(obj)

    def get_block(self, conn: Connection, block_id: str) -> dict[str, Any]:
        obj = self._readable(conn, block_id)
        if obj.kind == "data_source":
            raise _not_found(obj.id)
        if (
            obj.kind in ("page", "database")
            and not self.ws.settings.blocks_endpoint_for_pages_and_databases
        ):
            raise _not_found(obj.id)
        return self.block_json(obj)

    def get_block_children(
        self, conn: Connection, block_id: str, cursor: str | None, page_size: Any
    ) -> dict[str, Any]:
        obj = self._readable(conn, block_id)
        if obj.kind not in ("page", "block"):
            raise MockError(400, "validation_error", f"{obj.id} has no block children.")
        children = [self.block_json(child) for child in self._live_children(obj)]
        return _paginate(children, cursor, page_size, "block")

    def query_data_source(
        self, conn: Connection, data_source_id: str, body: dict[str, Any]
    ) -> dict[str, Any]:
        ds = self._readable(conn, data_source_id)
        if ds.kind != "data_source":
            raise _not_found(ds.id)
        rows = sorted(
            (
                obj
                for obj in self.ws.objects.values()
                if obj.kind == "page"
                and obj.parent_id == ds.id
                and not obj.in_trash
                and self.ws.can_read(conn, obj)
            ),
            key=lambda obj: (obj.created, obj.id),
        )
        return _paginate(
            [self.page_json(row) for row in rows],
            body.get("start_cursor"),
            body.get("page_size"),
            "page_or_data_source",
        )

    def search(
        self, conn: Connection, body: dict[str, Any], now: float
    ) -> dict[str, Any]:
        """Pages and data sources that the connection reads. Rules of the
        settings: descendants, lag, omitted ids."""
        settings = self.ws.settings
        search_filter = body.get("filter") or {}
        wanted = (
            search_filter.get("value")
            if search_filter.get("property") == "object"
            else None
        )
        if wanted not in (None, "page", "data_source"):
            raise MockError(400, "validation_error", f"Unknown filter value {wanted}.")
        in_trash = bool(search_filter.get("in_trash", False))
        query = str(body.get("query") or "").lower()
        omitted = {normalize_id(object_id) for object_id in settings.search_omit_ids}
        results: list[NotionObject] = []
        for obj in self.ws.objects.values():
            if obj.kind not in ("page", "data_source"):
                continue
            if wanted is not None and obj.kind != wanted:
                continue
            if obj.in_trash != in_trash or obj.id in omitted:
                continue
            if query and query not in obj.title.lower():
                continue
            root = self.ws.shared_root(conn, obj)
            if root is None:
                continue
            # A data source counts as shared with its database.
            shared_object = (
                obj.parent_id if obj.kind == "data_source" and obj.parent_id else obj.id
            )
            if not settings.search_returns_descendants and root != shared_object:
                continue
            if now - self.ws.shared_at(conn, root) < settings.search_lag_s:
                continue
            results.append(obj)
        sort = body.get("sort") or {}
        if sort.get("timestamp") == "last_edited_time":
            results.sort(
                key=lambda obj: (obj.edited, obj.id),
                reverse=sort.get("direction") == "descending",
            )
        else:
            results.sort(key=lambda obj: (obj.created, obj.id))
        shapes = [
            self.page_json(obj) if obj.kind == "page" else self.data_source_json(obj)
            for obj in results
        ]
        return _paginate(
            shapes,
            body.get("start_cursor"),
            body.get("page_size"),
            "page_or_data_source",
        )
