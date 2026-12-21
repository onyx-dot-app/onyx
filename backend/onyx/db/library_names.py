"""Name rules of Library files and folders: one name per folder, ignoring
case. A file's name is its effective name
(`chat_artifact_sql.newest_available_version`). Every writer that places a
file in a folder sets ChatArtifact.name, so the name checks of a folder
compare that column, as the unique index uq_chat_artifact_folder_name does."""

import re
import unicodedata
from uuid import UUID

from sqlalchemy import ColumnElement, Select, func, select, true
from sqlalchemy.orm import Session

from onyx.db.chat_artifact_sql import newest_available_version
from onyx.db.library_types import ItemKind, LibraryItemRef
from onyx.db.models import ChatArtifact, ChatArtifactVersion, FileRecord, LibraryFolder
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.features.sandbox.harness_base import (
    MAX_NAME_BYTES,
    MAX_NAME_CHARS,
)
from onyx.tools.tool_implementations.sandbox.models import (
    artifact_extension,
    split_extension,
)

# A " (n)" copy number at the end of a stem.
_COPY_NUMBER = re.compile(r"^(?P<base>.*?) \((?P<number>[1-9][0-9]{0,8})\)$", re.DOTALL)
_MAX_COPY_NUMBER = 999_999_999

# Invisible characters that change how a name shows: bidi controls, zero-width
# space and word joiner, BOM. ZWJ and ZWNJ stay (emoji and some scripts).
_HIDDEN_CHARACTERS = frozenset(
    "؜᠎​‎‏⁠⁡⁢⁣⁤﻿"
    + "".join(chr(code) for code in range(0x202A, 0x202F))
    + "".join(chr(code) for code in range(0x2066, 0x206A))
)
_REJECTED_CATEGORIES = frozenset({"Cc", "Zl", "Zp"})


def validate_item_name(name: str) -> str:
    """`name`, NFC and without surrounding whitespace, when it is a valid
    item name; else OnyxError(INVALID_INPUT)."""
    stripped = unicodedata.normalize("NFC", name).strip()
    if not stripped:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, "A name cannot be empty.")
    if stripped in (".", ".."):
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, f"{stripped!r} is not a name.")
    if "/" in stripped:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, "A name cannot contain '/'.")
    if any(
        char in _HIDDEN_CHARACTERS or unicodedata.category(char) in _REJECTED_CATEGORIES
        for char in stripped
    ):
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "A name cannot contain control, line break or invisible characters.",
        )
    if len(stripped) > MAX_NAME_CHARS or len(stripped.encode()) > MAX_NAME_BYTES:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"A name can have at most {MAX_NAME_CHARS} characters.",
        )
    return stripped


def validate_file_rename(new_name: str, current: str) -> str:
    """`new_name` (`validate_item_name`) as the new name of the file named
    `current`: it keeps the extension of `current` (`artifact_extension`),
    in any case, after a non-empty stem, as the extension gives the file's
    type. Else OnyxError(INVALID_INPUT)."""
    new_name = validate_item_name(new_name)
    extension = artifact_extension(current)
    if artifact_extension(new_name) != extension:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"The file's content is {current}, so its name "
            + (
                "must have no extension"
                if extension is None
                else f"must end in {'.' + extension!r}"
            ),
        )
    if extension is not None and not split_extension(new_name)[0]:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"{new_name!r} has no name before its extension",
        )
    return new_name


def file_name_select() -> tuple[Select, ColumnElement[str]]:
    """A select from ChatArtifact with each file's effective name, and that
    name."""
    newest = newest_available_version()
    name = func.coalesce(ChatArtifact.name, newest.c.name)
    return select(ChatArtifact.id).outerjoin(newest, true()), name


def effective_file_name(db_session: Session, artifact_id: UUID) -> str | None:
    """The file's rename, else its newest available version's file name.
    None when the file has no available version."""
    file_query, file_name = file_name_select()
    return db_session.scalar(
        file_query.with_only_columns(file_name).where(ChatArtifact.id == artifact_id)
    )


def name_taken(
    db_session: Session,
    folder_id: UUID,
    name: str,
    *,
    exclude: LibraryItemRef | None = None,
) -> LibraryItemRef | None:
    """The item in `folder_id`, other than `exclude`, whose name is `name`
    ignoring case; None when there is none. A
    folder comes before a file."""
    folder_query = select(LibraryFolder.id).where(
        LibraryFolder.parent_id == folder_id,
        func.lower(LibraryFolder.name) == func.lower(name),
    )
    if exclude is not None and exclude.kind == ItemKind.FOLDER:
        folder_query = folder_query.where(LibraryFolder.id != exclude.id)
    folder = db_session.scalar(folder_query.limit(1))
    if folder is not None:
        return LibraryItemRef(kind=ItemKind.FOLDER, id=folder)

    file_query = select(ChatArtifact.id).where(
        ChatArtifact.folder_id == folder_id,
        func.lower(ChatArtifact.name) == func.lower(name),
    )
    if exclude is not None and exclude.kind == ItemKind.FILE:
        file_query = file_query.where(ChatArtifact.id != exclude.id)
    file = db_session.scalar(file_query.limit(1))
    return None if file is None else LibraryItemRef(kind=ItemKind.FILE, id=file)


def next_free_name(
    db_session: Session, folder_id: UUID, name: str, *, kind: ItemKind
) -> str:
    """`name` when no item in `folder_id` takes it, else the first free
    "stem (n)" name, n from 2, with a file's extension after it:
    "report.pdf" -> "report (2).pdf". A folder name has no extension."""
    root, extension, _ = _numbering(name, kind)
    # Every candidate starts with the root cut for the longest copy number.
    prefix = _cut(root, _suffix(_MAX_COPY_NUMBER, extension))[:32]
    taken = taken_names(db_session, folder_id, prefix)
    while True:
        candidate = free_name(name, kind=kind, taken=taken)
        # Postgres lower() can differ from str.lower() outside ASCII.
        if name_taken(db_session, folder_id, candidate) is None:
            return candidate
        taken.add(candidate.lower())


def free_name(name: str, *, kind: ItemKind, taken: set[str]) -> str:
    """`name`, or the first "stem (n)" name, n from 2 (from the next number
    when `name` already ends in " (n)"), whose lowercase form is not in
    `taken`. The stem is cut so that the name fits the name limits."""
    if name.lower() not in taken:
        return name
    root, extension, number = _numbering(name, kind)
    while True:
        suffix = _suffix(number, extension)
        candidate = f"{_cut(root, suffix)}{suffix}"
        if candidate.lower() not in taken:
            return candidate
        number += 1


def _numbering(name: str, kind: ItemKind) -> tuple[str, str, int]:
    """The root that a copy number follows, the extension after the number
    ("" for none), and the first number. The number goes after a file's
    whole name when its stem is empty (".env") or its extension leaves no
    room for the stem."""
    stem, extension = name, ""
    if kind == ItemKind.FILE:
        file_stem, file_extension = split_extension(name)
        if file_extension is not None:
            stem, extension = file_stem, f".{file_extension}"
    root, number = _copy_number(stem)
    if extension and not _cut(root, _suffix(_MAX_COPY_NUMBER, extension)):
        root, number = _copy_number(name)
        extension = ""
    return root, extension, number


def _copy_number(stem: str) -> tuple[str, int]:
    """`stem` without a " (n)" at its end, and n + 1 (2 without one)."""
    match = _COPY_NUMBER.match(stem)
    if match is None:
        return stem, 2
    return match.group("base"), int(match.group("number")) + 1


def _suffix(number: int, extension: str) -> str:
    return f" ({number}){extension}"


def _cut(root: str, suffix: str) -> str:
    """The start of `root` that fits the name limits before `suffix`."""
    room_bytes = max(0, MAX_NAME_BYTES - len(suffix.encode()))
    room_chars = max(0, MAX_NAME_CHARS - len(suffix))
    return root.encode()[:room_bytes].decode(errors="ignore")[:room_chars]


def taken_names(db_session: Session, folder_id: UUID, prefix: str) -> set[str]:
    """The lowercase names of the items in `folder_id` that
    start with `prefix`, ignoring case."""
    lower_prefix = prefix.lower()
    folder_names = select(LibraryFolder.name.label("name")).where(
        LibraryFolder.parent_id == folder_id,
        func.lower(LibraryFolder.name).startswith(lower_prefix, autoescape=True),
    )
    file_names = select(ChatArtifact.name.label("name")).where(
        ChatArtifact.folder_id == folder_id,
        func.lower(ChatArtifact.name).startswith(lower_prefix, autoescape=True),
    )
    names = db_session.scalars(folder_names.union(file_names)).all()
    return {name.lower() for name in names}


def lowered_names_taken(
    db_session: Session, folder_id: UUID, lowered_names: list[str]
) -> set[str]:
    """The names of `lowered_names` (lowercased by Postgres lower()) that
    an item in `folder_id` takes, in one query."""
    if not lowered_names:
        return set()
    folder_names = select(func.lower(LibraryFolder.name)).where(
        LibraryFolder.parent_id == folder_id,
        func.lower(LibraryFolder.name).in_(lowered_names),
    )
    file_names = select(func.lower(ChatArtifact.name)).where(
        ChatArtifact.folder_id == folder_id,
        func.lower(ChatArtifact.name).in_(lowered_names),
    )
    return set(db_session.scalars(folder_names.union(file_names)))


def name_taken_error(name: str) -> OnyxError:
    return OnyxError(
        OnyxErrorCode.CONFLICT, f"An item named {name!r} already exists here."
    )


def raise_if_taken(
    db_session: Session,
    folder_id: UUID,
    name: str,
    *,
    exclude: LibraryItemRef | None = None,
) -> None:
    if name_taken(db_session, folder_id, name, exclude=exclude) is not None:
        raise name_taken_error(name)


UNNAMED_FILE = "Untitled"


def item_name(db_session: Session, item: LibraryItemRef) -> str:
    if item.kind == ItemKind.FOLDER:
        return db_session.execute(
            select(LibraryFolder.name).where(LibraryFolder.id == item.id)
        ).scalar_one()
    name = effective_file_name(db_session, item.id)
    if name is not None:
        return name
    # No available version: a restore must still not fail on the name.
    fallback = db_session.scalar(
        select(func.coalesce(FileRecord.display_name, ChatArtifactVersion.file_id))
        .select_from(ChatArtifactVersion)
        .outerjoin(FileRecord, FileRecord.file_id == ChatArtifactVersion.file_id)
        .where(ChatArtifactVersion.artifact_id == item.id)
        .order_by(ChatArtifactVersion.version.desc())
        .limit(1)
    )
    return fallback or UNNAMED_FILE
