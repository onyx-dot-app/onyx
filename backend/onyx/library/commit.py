"""Commit an agent's copy of a Library file as its next version.

The agent edited a copy of version `base`. Other chats may have added
versions since. `commit_version` reads the newest version ("head") without a
lock, merges the copy into it (`merge3`), and saves the result with a
compare-and-swap on head (`save_chat_artifact(expected_version=head)`). When
another save wins the compare, the loop merges again with the old head as
the base and the merged text as the copy. This is agent-wiki's
`commit_and_fan_out` loop.

A base is only safe while its number names the same text forever: versions
are never deleted except with their whole file, so numbers are never reused
(db/chat.py:save_chat_artifact).

No database session is open across a file store call, and nothing here
touches the VM."""

import hashlib
import posixpath
import re
from collections.abc import Callable
from io import BytesIO
from typing import Final
from uuid import UUID

from pydantic import BaseModel

from onyx.db.chat import save_chat_artifact
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.library import (
    LibraryError,
    LibraryHead,
    LibraryVersionRef,
    get_library_head,
    get_library_version_ref,
    library_version_writers,
    set_library_version_sha256,
)
from onyx.file_store.file_store import get_default_file_store
from onyx.library.merge import (
    HEAD_MARKER,
    YOURS_MARKER,
    MergeConflict,
    merge3,
    unified_diff,
)
from onyx.library.models import (
    ArtifactById,
    ArtifactNotFound,
    ArtifactVersionConflict,
    Conflict,
    KeptTitle,
    Merged,
    PublishedFile,
    Saved,
    Stale,
    Unchanged,
)

# Attempts of the read-merge-save loop before the commit gives up.
COMMIT_MAX_ATTEMPTS: Final = 4
# A text file above either limit merges as a binary file: the merge cost grows
# with its size.
MERGE_MAX_BYTES: Final = 2 << 20
MERGE_MAX_LINES: Final = 20_000
HEAD_LABEL_PREFIX: Final = "library v"
YOURS_LABEL: Final = "your copy"
_HEAD_MARKER_LINE: Final = re.compile(
    re.escape(HEAD_MARKER + HEAD_LABEL_PREFIX) + r"[0-9]+"
)
_YOURS_MARKER_LINE: Final = YOURS_MARKER + YOURS_LABEL
_BOM: Final = "﻿"
# Extensions of files that hold text. A file without an extension holds text
# when it has no NUL byte. A notebook (.ipynb) is JSON that does not merge
# by lines, so it is not here.
TEXT_EXTENSIONS: Final = frozenset(
    {
        "md",
        "markdown",
        "txt",
        "text",
        "csv",
        "tsv",
        "json",
        "jsonl",
        "yaml",
        "yml",
        "toml",
        "ini",
        "cfg",
        "conf",
        "env",
        "properties",
        "xml",
        "html",
        "htm",
        "css",
        "scss",
        "svg",
        "js",
        "jsx",
        "mjs",
        "cjs",
        "ts",
        "tsx",
        "vue",
        "py",
        "go",
        "java",
        "kt",
        "kts",
        "scala",
        "rb",
        "rs",
        "swift",
        "c",
        "cc",
        "cpp",
        "h",
        "hpp",
        "cs",
        "php",
        "pl",
        "lua",
        "r",
        "sql",
        "sh",
        "bash",
        "zsh",
        "rst",
        "tex",
        "log",
        "mermaid",
        "mmd",
    }
)


def head_label(version: int) -> str:
    return f"{HEAD_LABEL_PREFIX}{version}"


class Trashed(LibraryError):
    def __init__(self, name: str) -> None:
        super().__init__(
            f"Not saved: {name} is in the Trash. Ask the user to restore it, "
            "then publish again."
        )


class CommitBusy(LibraryError):
    def __init__(self, name: str) -> None:
        super().__init__(f"Not saved: other chats kept changing {name}. Publish again.")


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_text(name: str, data: bytes) -> str | None:
    """The text of a file that holds text: UTF-8 bytes, and a name with a
    text extension, or with no extension and no NUL byte. Else None."""
    extension = posixpath.splitext(name)[1].removeprefix(".").lower()
    if extension and extension not in TEXT_EXTENSIONS:
        return None
    if not extension and b"\0" in data:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def mergeable_text(name: str, data: bytes) -> str | None:
    """The text of a file that merges by lines (`file_text` within the merge
    limits), else None."""
    if len(data) > MERGE_MAX_BYTES:
        return None
    text = file_text(name, data)
    if text is None or max(text.count("\n"), text.count("\r")) > MERGE_MAX_LINES:
        return None
    return text


def marked_regions(text: str, *, new_file: bool) -> int:
    """The conflict regions that our labeled marker lines show in `text`:
    the larger count of `<<<<<<< library v<N>` and `>>>>>>> your copy`
    lines. A new file counts only when it has both, as a file of another
    tool can hold one of them."""
    heads = yours = 0
    for line in text.removeprefix(_BOM).splitlines():
        if _HEAD_MARKER_LINE.fullmatch(line):
            heads += 1
        elif line == _YOURS_MARKER_LINE:
            yours += 1
    if new_file and not (heads and yours):
        return 0
    return max(heads, yours)


def _read(stored_file_id: str) -> bytes:
    return get_default_file_store().read_file(stored_file_id, mode="b").read()


def _version_sha(version: LibraryVersionRef) -> str:
    """The version's hash, computed and stored when it has none."""
    if version.content_sha256 is not None:
        return version.content_sha256
    digest = sha256(_read(version.file_id))
    set_library_version_sha256(version.file_id, digest)
    return digest


class _Writers(BaseModel):
    """Who wrote a range of versions: the titles of the other chats, in
    version order without repeats, and whether the submitting chat wrote
    any of them."""

    others: list[str]
    this_chat: bool


def _writers(file_id: UUID, after: int, upto: int, chat_session_id: UUID) -> _Writers:
    with get_session_with_current_tenant() as db_session:
        rows = library_version_writers(db_session, file_id, after, upto)
    return _Writers(
        others=list(
            dict.fromkeys(
                title
                for _, writer, title in rows
                if title is not None and writer != chat_session_id
            )
        ),
        this_chat=any(writer == chat_session_id for _, writer, _ in rows),
    )


def _head(file_id: UUID, name: str) -> LibraryHead:
    with get_session_with_current_tenant() as db_session:
        head = get_library_head(db_session, file_id)
    if head is None:
        raise ArtifactNotFound(file_id)
    if head.trashed:
        raise Trashed(name)
    return head


def commit_version(
    file_id: UUID,
    base_version: int | None,
    yours: bytes,
    *,
    name: str,
    mime_type: str,
    title: str | None | KeptTitle,
    chat_session_id: UUID,
    user_id: UUID,
    reason: str | None,
    thumbnail: bytes | None = None,
    preview_pdf: bytes | None = None,
) -> Saved | Merged | Unchanged | Conflict | Stale:
    """Save `yours`, a copy of the file `file_id` based on `base_version`,
    as its next version, merged with the versions after the base. With no
    base (a deliberate overwrite), `yours` becomes the next version of the
    head that this reads. A file that does not merge and has a newer version
    is Stale.

    Raises ArtifactNotFound for a file that is gone, Trashed for a trashed
    one, and CommitBusy when other saves win the compare COMMIT_MAX_ATTEMPTS
    times. The version records `chat_session_id` and `user_id` as its
    writer. The thumbnail and preview go with a version that is exactly
    `yours`."""
    head = _head(file_id, name)
    yours_sha = sha256(yours)

    def save(content: bytes, content_sha: str, expected: int) -> PublishedFile:
        rendered = content_sha == yours_sha
        return save_chat_artifact(
            content,
            name=name,
            mime_type=mime_type,
            title=title,
            thumbnail=thumbnail if rendered else None,
            # A new stream for each try: a lost compare read the last one.
            preview_pdf=BytesIO(preview_pdf)
            if rendered and preview_pdf is not None
            else None,
            target=ArtifactById(artifact_id=file_id),
            expected_version=expected,
            version_reason=reason,
            writer_chat_session_id=chat_session_id,
            writer_user_id=user_id,
            content_sha256=content_sha,
        )

    if base_version is None:
        return _overwrite(file_id, head, name, yours, yours_sha, save)

    with get_session_with_current_tenant() as db_session:
        base = get_library_version_ref(db_session, file_id, base_version)
    if base is None:
        raise LibraryError(
            f"{name} has no version {base_version}; its newest is v{head.version}. "
            f"Read v{head.version} into your work directory and edit that copy."
        )

    # The loop's copy is `yours` until a lost compare makes it the merged
    # text; the base moves forward with it.
    first_base = base
    first_base_text: str | None = None
    base_text: str | None = None
    yours_text: str | None = None
    current, current_sha = yours, yours_sha
    merged_text: str | None = None
    for _ in range(COMMIT_MAX_ATTEMPTS):
        head_sha = _version_sha(head)
        if current_sha == head_sha:
            return Unchanged(
                head_version=head.version,
                head_file_id=head.file_id,
                based_on=head.version,
                write_back=merged_text,
            )
        if head.version == base.version:
            try:
                saved = save(current, current_sha, head.version)
            except ArtifactVersionConflict:
                head = _head(file_id, name)
                continue
            if merged_text is None:
                return Saved(file=saved)
            if first_base_text is None or base_text is None:
                raise RuntimeError("Bug: a merged copy without its base texts")
            return _merged(
                file_id,
                chat_session_id,
                saved,
                first_base,
                first_base_text,
                base_text,
                merged_text,
            )
        if merged_text is None and yours_sha == _version_sha(base):
            head_writers = _writers(
                file_id, head.version - 1, head.version, chat_session_id
            )
            return Unchanged(
                head_version=head.version,
                head_file_id=head.file_id,
                based_on=base.version,
                head_writer=next(iter(head_writers.others), None),
                head_by_this_chat=head_writers.this_chat,
            )

        if merged_text is None and yours_text is None:
            yours_text = mergeable_text(name, yours)
        current_text = yours_text if merged_text is None else merged_text
        head_text = mergeable_text(name, _read(head.file_id))
        if base_text is None:
            base_text = mergeable_text(name, _read(base.file_id))
            first_base_text = base_text
        if current_text is None or head_text is None or base_text is None:
            return Stale(
                head_version=head.version,
                head_file_id=head.file_id,
                base_version=first_base.version,
            )
        merged = merge3(
            base_text,
            head_text,
            current_text,
            head_label=head_label(head.version),
            yours_label=YOURS_LABEL,
        )
        if isinstance(merged, MergeConflict):
            writers = _writers(
                file_id, first_base.version, head.version, chat_session_id
            )
            return Conflict(
                head_version=head.version,
                head_file_id=head.file_id,
                writers=writers.others,
                by_this_chat=writers.this_chat,
                write_back=merged.text,
                regions=merged.regions,
            )
        merged_bytes = merged.text.encode("utf-8")
        merged_sha = sha256(merged_bytes)
        if merged_sha == head_sha:
            return Unchanged(
                head_version=head.version,
                head_file_id=head.file_id,
                based_on=head.version,
                write_back=merged.text,
            )
        try:
            saved = save(merged_bytes, merged_sha, head.version)
        except ArtifactVersionConflict:
            base, base_text = head, head_text
            current, current_sha, merged_text = merged_bytes, merged_sha, merged.text
            head = _head(file_id, name)
            continue
        if first_base_text is None:
            raise RuntimeError("Bug: a merge without its base text")
        return _merged(
            file_id,
            chat_session_id,
            saved,
            first_base,
            first_base_text,
            head_text,
            merged.text,
        )
    raise CommitBusy(name)


def _overwrite(
    file_id: UUID,
    head: LibraryHead,
    name: str,
    yours: bytes,
    yours_sha: str,
    save: Callable[[bytes, str, int], PublishedFile],
) -> Saved | Unchanged:
    """`yours` as the next version of whichever head the save finds."""
    if yours_sha == _version_sha(head):
        return Unchanged(
            head_version=head.version, head_file_id=head.file_id, based_on=head.version
        )
    for _ in range(COMMIT_MAX_ATTEMPTS):
        try:
            return Saved(file=save(yours, yours_sha, head.version))
        except ArtifactVersionConflict:
            head = _head(file_id, name)
    raise CommitBusy(name)


def _merged(
    file_id: UUID,
    chat_session_id: UUID,
    saved: PublishedFile,
    first_base: LibraryVersionRef,
    first_base_text: str,
    head_text: str,
    merged_text: str,
) -> Merged:
    """The result of a save of a merged copy. `head_text` is the version
    that the save followed."""
    if saved.version is None:
        raise RuntimeError("Bug: a saved version without its number")
    head_version = saved.version - 1
    writers = _writers(file_id, first_base.version, head_version, chat_session_id)
    return Merged(
        file=saved,
        base_version=first_base.version,
        merged_with=list(range(first_base.version + 1, head_version + 1)),
        writers=writers.others,
        by_this_chat=writers.this_chat,
        write_back=merged_text,
        incoming_diff=unified_diff(
            first_base_text,
            head_text,
            f"v{first_base.version}",
            f"v{head_version}",
        ),
    )
