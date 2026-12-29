"""Pages of Library items as LibraryChild rows: a folder's children,
Recent, name search, and a given set of items."""

import re
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    ColumnElement,
    DateTime,
    Select,
    String,
    Subquery,
    and_,
    case,
    func,
    literal,
    null,
    select,
    true,
    union_all,
)
from sqlalchemy.orm import InstrumentedAttribute, Session, aliased
from sqlalchemy.sql.selectable import LateralFromClause

from onyx.db.chat_artifact_sql import (
    holds_terms,
    newest_available_version,
    search_terms,
)
from onyx.db.hierarchy import escape_like_pattern
from onyx.db.library_access import (
    has_no_library_access,
    hidden_from_search,
    owns_library_item,
    require_owned_item,
)
from onyx.db.library_types import ItemKind, LibraryItemRef
from onyx.db.library_views import (
    breadcrumbs,
    hidden_folder_names,
    nearest_hidden,
    owner_view,
)
from onyx.db.models import (
    ChatArtifact,
    ChatArtifactVersion,
    LibraryFolder,
    LibraryView,
    User,
)
from onyx.db.utils import SortOrder
from onyx.server.features.library.models import (
    LIBRARY_SUGGESTED_COUNT,
    LIBRARY_SUGGESTED_DAYS,
    LibraryChild,
    LibrarySort,
)

SortKey = ColumnElement[datetime] | InstrumentedAttribute[datetime | None]

_NO_SORT_KEY = null().cast(DateTime(timezone=True))


def file_rows(
    sort_key: SortKey = _NO_SORT_KEY, newest: LateralFromClause | None = None
) -> Select:
    """Library files with an available version, in the columns of a
    LibraryChild and `sort_key`. `newest` is the caller's
    newest_available_version(), when it filters on it."""
    if newest is None:
        newest = newest_available_version()
    return (
        select(
            literal(1).label("kind_order"),
            literal(ItemKind.FILE.value).label("kind"),
            ChatArtifact.id.label("id"),
            newest.c.name.label("name"),
            ChatArtifact.updated_at.label("updated_at"),
            newest.c.file_size.cast(BigInteger).label("size"),
            newest.c.file_type.cast(String).label("mime_type"),
            newest.c.file_id.cast(String).label("file_id"),
            (~hidden_from_search()).label("searchable"),
            sort_key.label("sort_key"),
        )
        .select_from(ChatArtifact)
        .join(newest, true())
        .where(ChatArtifact.folder_id.is_not(None))
    )


def folder_rows(sort_key: SortKey = _NO_SORT_KEY) -> Select:
    """Library folders other than drive roots, as in file_rows."""
    return (
        select(
            literal(0).label("kind_order"),
            literal(ItemKind.FOLDER.value).label("kind"),
            LibraryFolder.id.label("id"),
            LibraryFolder.name.label("name"),
            LibraryFolder.updated_at.label("updated_at"),
            null().cast(BigInteger).label("size"),
            null().cast(String).label("mime_type"),
            null().cast(String).label("file_id"),
            (~hidden_from_search(ItemKind.FOLDER)).label("searchable"),
            sort_key.label("sort_key"),
        )
        .select_from(LibraryFolder)
        .where(LibraryFolder.parent_id.is_not(None))
    )


def with_row_details(
    db_session: Session, user: User, children: list[LibraryChild]
) -> list[LibraryChild]:
    """`children` with their location (the path to the parent),
    the folder that turns their Searchable off, and their newest version's
    thumbnail and author, in a fixed number of queries. A file row's
    `file_id` names its newest version."""
    if not children:
        return children
    file_ids = [child.id for child in children if child.kind == ItemKind.FILE]
    folder_ids = [child.id for child in children if child.kind == ItemKind.FOLDER]
    places = union_all(
        select(
            ChatArtifact.id,
            ChatArtifact.folder_id.label("parent_id"),
            ChatArtifact.ancestor_ids,
            (~hidden_from_search()).label("searchable"),
        ).where(ChatArtifact.id.in_(file_ids)),
        select(
            LibraryFolder.id,
            LibraryFolder.parent_id,
            LibraryFolder.ancestor_ids,
            (~hidden_from_search(ItemKind.FOLDER)).label("searchable"),
        ).where(LibraryFolder.id.in_(folder_ids)),
    )
    parent_of: dict[UUID, UUID | None] = {}
    ancestors_of: dict[UUID, list[UUID]] = {}
    # Read with the location, so a move after the page query changes both.
    searchable_of: dict[UUID, bool] = {}
    for row in db_session.execute(places):
        parent_of[row.id] = row.parent_id
        ancestors_of[row.id] = list(row.ancestor_ids or [])
        searchable_of[row.id] = row.searchable
    # Only a row that search cannot find can have a folder that hides it.
    hidden = hidden_folder_names(
        db_session,
        {
            folder_id
            for item_id, searchable in searchable_of.items()
            if not searchable
            for folder_id in ancestors_of[item_id]
        },
    )
    parent_ids = {parent for parent in parent_of.values() if parent is not None}
    parents = db_session.scalars(
        select(LibraryFolder).where(LibraryFolder.id.in_(parent_ids))
    ).all()
    locations = breadcrumbs(db_session, user, parents)

    newest_ids = [child.file_id for child in children if child.file_id is not None]
    versions = {
        (row.artifact_id, row.file_id): row
        for row in db_session.execute(
            select(  # ty: ignore[no-matching-overload]
                ChatArtifactVersion.file_id,
                ChatArtifactVersion.artifact_id,
                ChatArtifactVersion.version,
                ChatArtifactVersion.thumbnail_file_id,
                ChatArtifactVersion.created_by_user_id,
                User.email,
                func.coalesce(User.preferred_name, User.personal_name).label(
                    "author_name"
                ),
            )
            .outerjoin(User, User.id == ChatArtifactVersion.created_by_user_id)
            .where(
                ChatArtifactVersion.artifact_id.in_(file_ids),
                ChatArtifactVersion.file_id.in_(newest_ids),
            )
        )
    }

    detailed: list[LibraryChild] = []
    for child in children:
        row = child.model_copy()
        parent_id = parent_of.get(child.id)
        row.location = locations.get(parent_id, []) if parent_id else []
        row.searchable = searchable_of.get(child.id, child.searchable)
        if not row.searchable:
            row.searchable_off_by_folder = nearest_hidden(
                ancestors_of.get(child.id, []), hidden
            )
        version = versions.get((child.id, child.file_id))
        if version is not None:
            row.thumbnail_file_id = version.thumbnail_file_id
            row.newest_version = version.version
            row.newest_made_by_onyx = version.created_by_user_id is None
            row.newest_author = owner_view(
                version.created_by_user_id, version.email, version.author_name
            )
        detailed.append(row)
    return detailed


def page_of_items(
    db_session: Session,
    user: User,
    items: Subquery,
    *,
    page: int,
    page_size: int,
    by_name: bool = False,
    order_by: Sequence[ColumnElement] | None = None,
) -> tuple[list[LibraryChild], int]:
    """One page of `items` (file_rows / folder_rows columns) and the total.
    In `order_by`, else newest `sort_key` first, or folders first by name
    when `by_name`."""
    if order_by is None:
        order_by = (
            [items.c.kind_order, func.lower(items.c.name)]
            if by_name
            else [items.c.sort_key.desc().nulls_last(), func.lower(items.c.name)]
        )
    rows = db_session.execute(
        select(items, func.count().over().label("total"))
        .order_by(*order_by, items.c.id)
        .offset(page * page_size)
        .limit(page_size)
    ).all()
    if rows:
        total = rows[0].total
    elif page > 0:
        # A page past the end has no row to carry the total.
        total = db_session.scalar(select(func.count()).select_from(items)) or 0
    else:
        total = 0
    children = [
        LibraryChild(
            kind=ItemKind(row.kind),
            id=row.id,
            name=row.name,
            updated_at=row.updated_at,
            size=row.size,
            mime_type=row.mime_type,
            file_id=row.file_id,
            searchable=row.searchable,
        )
        for row in rows
    ]
    return with_row_details(db_session, user, children), total


def list_children(
    db_session: Session,
    user: User,
    folder_id: UUID,
    *,
    page: int,
    page_size: int,
    sort: LibrarySort,
    order: SortOrder,
    kind: ItemKind | None = None,
) -> tuple[list[LibraryChild], int]:
    """One page (0-based) of the folders and files in `folder`, folders
    first, and the total count. `kind` keeps only that kind. The user must
    own `folder`. A file with no available version is not listed."""
    require_owned_item(
        db_session, user, LibraryItemRef(kind=ItemKind.FOLDER, id=folder_id)
    )
    parts = []
    if kind in (None, ItemKind.FOLDER):
        parts.append(folder_rows().where(LibraryFolder.parent_id == folder_id))
    if kind in (None, ItemKind.FILE):
        parts.append(file_rows().where(ChatArtifact.folder_id == folder_id))
    children = union_all(*parts).subquery("children")
    sort_column = {
        LibrarySort.NAME: func.lower(children.c.name),
        LibrarySort.UPDATED: children.c.updated_at,
        LibrarySort.SIZE: children.c.size,
    }[sort]
    sort_key = sort_column.desc() if order == SortOrder.DESC else sort_column.asc()
    return page_of_items(
        db_session,
        user,
        children,
        page=page,
        page_size=page_size,
        order_by=[
            children.c.kind_order,
            sort_key.nulls_last(),
            func.lower(children.c.name),
        ],
    )


def list_recent(
    db_session: Session, user: User, *, page: int, page_size: int
) -> tuple[list[LibraryChild], int]:
    """The files the user opened or saved a version of and still owns, the
    most recent first."""
    if has_no_library_access(user):
        return [], 0
    activity = union_all(
        select(
            LibraryView.file_id.label("file_id"),
            LibraryView.last_opened_at.label("at"),
        ).where(LibraryView.user_id == user.id),
        select(
            ChatArtifactVersion.artifact_id.label("file_id"),
            ChatArtifactVersion.created_at.label("at"),
        ).where(ChatArtifactVersion.created_by_user_id == user.id),
    ).subquery("activity")
    recent = (
        select(activity.c.file_id, func.max(activity.c.at).label("at"))
        .group_by(activity.c.file_id)
        .subquery("recent")
    )
    files = (
        file_rows(recent.c.at)
        .join(recent, recent.c.file_id == ChatArtifact.id)
        .where(owns_library_item(user, ItemKind.FILE))
        .subquery("items")
    )
    return page_of_items(db_session, user, files, page=page, page_size=page_size)


def list_suggested(db_session: Session, user: User) -> list[LibraryChild]:
    """Up to LIBRARY_SUGGESTED_COUNT of the user's files whose newest
    version Onyx made in the last LIBRARY_SUGGESTED_DAYS days, newest first;
    then the user's most recently changed files fill the rest."""
    if has_no_library_access(user):
        return []
    newest = newest_available_version()
    newest_version = aliased(ChatArtifactVersion, name="newest_version")
    made_at = newest_version.created_at
    by_onyx = (
        file_rows(made_at, newest)
        .join(
            newest_version,
            and_(
                newest_version.artifact_id == ChatArtifact.id,
                newest_version.version == newest.c.version,
            ),
        )
        .where(
            made_at >= datetime.now(UTC) - timedelta(days=LIBRARY_SUGGESTED_DAYS),
            newest_version.created_by_user_id.is_(None),
            owns_library_item(user, ItemKind.FILE),
        )
        .subquery("items")
    )
    suggested, _ = page_of_items(
        db_session, user, by_onyx, page=0, page_size=LIBRARY_SUGGESTED_COUNT
    )
    missing = LIBRARY_SUGGESTED_COUNT - len(suggested)
    if missing <= 0:
        return suggested
    own = (
        file_rows(ChatArtifact.updated_at)
        .where(
            owns_library_item(user, ItemKind.FILE),
            ChatArtifact.id.not_in([child.id for child in suggested]),
        )
        .subquery("items")
    )
    fill, _ = page_of_items(db_session, user, own, page=0, page_size=missing)
    return suggested + fill


def _relevance_order(
    items: Subquery, query: str, terms: Sequence[str]
) -> list[ColumnElement]:
    """A name that starts with `query`, then one with a word that starts with
    its first term, then any other match; the newest first within each."""
    name = func.lower(items.c.name)
    first = terms[0].lower()
    starts = name.like(f"{escape_like_pattern(query.lower())}%", escape="\\")
    word_starts = name.op("~")(f"(^|[^[:alnum:]]){re.escape(first)}")
    return [
        case((starts, 0), (word_starts, 1), else_=2),
        items.c.updated_at.desc(),
        name,
    ]


def search_names(
    db_session: Session,
    user: User,
    q: str,
    *,
    page: int,
    page_size: int,
    by_relevance: bool = False,
) -> tuple[list[LibraryChild], int]:
    """The files and folders the user owns whose name holds each term of `q`
    (`search_terms`: ignoring case and word order), so "duck poem" finds
    "duck-poem.md". The tools' name search uses the same terms. Folders
    first, then by name; or `_relevance_order` when `by_relevance`."""
    query = q.strip()
    terms = search_terms(query)
    if not terms or has_no_library_access(user):
        return [], 0
    newest = newest_available_version()
    # The name filter is in each branch, so the access check runs only on
    # the matches.
    files = file_rows(newest=newest).where(
        holds_terms(newest.c.name, terms),
        owns_library_item(user, ItemKind.FILE),
    )
    folders = folder_rows().where(
        holds_terms(LibraryFolder.name, terms),
        owns_library_item(user, ItemKind.FOLDER),
    )
    items = union_all(folders, files).subquery("matches")
    return page_of_items(
        db_session,
        user,
        items,
        page=page,
        page_size=page_size,
        by_name=True,
        order_by=_relevance_order(items, query, terms) if by_relevance else None,
    )


def library_children(
    db_session: Session, user: User, items: Sequence[LibraryItemRef]
) -> list[LibraryChild]:
    """The live items in `items` as LibraryChild rows, folders first by
    name. The caller checks that the user owns each item first."""
    if not items:
        return []
    files = file_rows().where(
        ChatArtifact.id.in_([item.id for item in items if item.kind == ItemKind.FILE]),
    )
    folders = folder_rows().where(
        LibraryFolder.id.in_(
            [item.id for item in items if item.kind == ItemKind.FOLDER]
        ),
    )
    rows = union_all(folders, files).subquery("items")
    children, _ = page_of_items(
        db_session, user, rows, page=0, page_size=len(items), by_name=True
    )
    return children
