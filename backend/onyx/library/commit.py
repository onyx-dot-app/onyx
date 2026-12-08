"""Commit an agent's copy of a Library file as its next version.

The agent edited a copy of version `base`. Other chats may have added
versions since. `commit_version` reads the newest version ("head") without a
lock, merges the copy into it (`merge3`), and saves the result with a
compare-and-swap on head (`save_chat_artifact(expected_version=head)`). When
another save wins the compare, the loop merges again with the old head as
the base and the merged text as the copy. This is agent-wiki's
`commit_and_fan_out` loop.

No database session is open across a file store call, and nothing here
touches the VM."""

import hashlib
from typing import IO, Annotated, Final, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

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
from onyx.library.merge import ConflictRegion, MergeConflict, merge3, unified_diff
from onyx.tools.tool_implementations.sandbox.models import (
    ArtifactById,
    ArtifactNotFound,
    ArtifactVersionConflict,
    KeptTitle,
    PublishedFile,
)

# Attempts of the read-merge-save loop before the commit gives up.
COMMIT_MAX_ATTEMPTS: Final = 4
# A text file above either limit merges as a binary file: the merge cost grows
# with its size.
MERGE_MAX_BYTES: Final = 2 << 20
MERGE_MAX_LINES: Final = 20_000
YOURS_LABEL: Final = "your copy"
# Extensions whose files merge line by line when they decode as UTF-8.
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
        "xml",
        "html",
        "htm",
        "css",
        "svg",
        "js",
        "jsx",
        "mjs",
        "ts",
        "tsx",
        "py",
        "sql",
        "sh",
        "rst",
        "tex",
        "log",
        "mermaid",
        "mmd",
    }
)


def head_label(version: int) -> str:
    return f"library v{version}"


class Saved(BaseModel):
    """The copy is the new version, with nothing to merge."""

    model_config = ConfigDict(frozen=True)

    kind: Literal["saved"] = "saved"
    file: PublishedFile


class Merged(BaseModel):
    """Newer versions merged cleanly into the copy; `merged_text` is the new
    version."""

    model_config = ConfigDict(frozen=True)

    kind: Literal["merged"] = "merged"
    file: PublishedFile
    base_version: int
    # The versions that came in after the base: base + 1 to the last head.
    merged_with: list[int]
    # The titles of the other chats that wrote them ("" for an untitled
    # chat), and whether the submitting chat wrote some of them.
    writers: list[str]
    by_this_chat: bool = False
    merged_text: str
    # base → the last head, the changes that came in.
    incoming_diff: str


class Unchanged(BaseModel):
    """Nothing to save. `based_on` is the version that the copy now matches
    or still is based on. `write_back` is the text the copy should hold,
    when the copy differs from it."""

    model_config = ConfigDict(frozen=True)

    kind: Literal["unchanged"] = "unchanged"
    head_version: int
    based_on: int
    write_back: str | None = None
    # The title of the other chat that wrote the head; None for no chat.
    head_writer: str | None = None
    # The submitting chat wrote the head.
    head_by_this_chat: bool = False


class Conflict(BaseModel):
    """Not saved: the copy and newer versions changed the same lines. `text`
    holds both sides between markers."""

    model_config = ConfigDict(frozen=True)

    kind: Literal["conflict"] = "conflict"
    head_version: int
    # As in Merged.
    writers: list[str]
    by_this_chat: bool = False
    text: str
    regions: list[ConflictRegion]


CommitResult = Annotated[
    Saved | Merged | Unchanged | Conflict, Field(discriminator="kind")
]


class Stale(LibraryError):
    """A file that does not merge (binary, or text over the merge limits)
    has a newer version than the copy's base."""

    def __init__(self, name: str, current_version: int, base_version: int) -> None:
        super().__init__(
            f"Not saved: {name} changed to v{current_version} since your "
            f"v{base_version}. Read v{current_version} into your work "
            "directory, redo your change, publish again."
        )
        self.current_version = current_version


class Trashed(LibraryError):
    def __init__(self, name: str) -> None:
        super().__init__(
            f"{name} is in the Trash. Ask the user to restore it, or publish "
            "your copy as a new file."
        )


class CommitBusy(LibraryError):
    def __init__(self, name: str) -> None:
        super().__init__(f"Not saved: other chats kept changing {name}. Publish again.")


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def mergeable_text(name: str, data: bytes) -> str | None:
    """The text of a file that merges by lines, else None."""
    _, dot, extension = name.rpartition(".")
    if not dot or extension.lower() not in TEXT_EXTENSIONS:
        return None
    if len(data) > MERGE_MAX_BYTES:
        return None
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if text.count("\n") > MERGE_MAX_LINES:
        return None
    return text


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
    preview_pdf: IO[bytes] | None = None,
) -> Saved | Merged | Unchanged | Conflict:
    """Save `yours`, a copy of the file `file_id` based on `base_version`,
    as its next version, merged with the versions after the base. With no
    base (a deliberate overwrite), `yours` becomes the next version of the
    head that this reads.

    Raises ArtifactNotFound for a file that is gone, Trashed for a trashed
    one, Stale when a file that does not merge has a newer version, and
    CommitBusy when other saves win the compare COMMIT_MAX_ATTEMPTS times.
    The version records `chat_session_id` and `user_id` as its writer. The
    thumbnail and preview go with a version that is exactly `yours`."""
    head = _head(file_id, name)
    yours_sha = sha256(yours)

    def save(content: bytes, expected: int, rendered: bool) -> PublishedFile:
        return save_chat_artifact(
            content,
            name=name,
            mime_type=mime_type,
            title=title,
            thumbnail=thumbnail if rendered else None,
            preview_pdf=preview_pdf if rendered else None,
            target=ArtifactById(artifact_id=file_id),
            expected_version=expected,
            version_reason=reason,
            writer_chat_session_id=chat_session_id,
            writer_user_id=user_id,
        )

    if base_version is None:
        if yours_sha == _version_sha(head):
            return Unchanged(head_version=head.version, based_on=head.version)
        for _ in range(COMMIT_MAX_ATTEMPTS):
            try:
                return Saved(file=save(yours, head.version, True))
            except ArtifactVersionConflict:
                head = _head(file_id, name)
        raise CommitBusy(name)

    with get_session_with_current_tenant() as db_session:
        base = get_library_version_ref(db_session, file_id, base_version)
    if base is None:
        raise LibraryError(
            f"{name} has no version {base_version}; its newest is v{head.version}. "
            f"Read v{head.version} into your work directory and edit that copy."
        )

    # The texts of the loop: the original base, and the current base and
    # copy, which a lost compare moves forward.
    first_base = base
    first_base_text: str | None = None
    base_text: str | None = None
    current_yours = yours
    for _ in range(COMMIT_MAX_ATTEMPTS):
        head_sha = _version_sha(head)
        if sha256(current_yours) == head_sha:
            return Unchanged(
                head_version=head.version,
                based_on=head.version,
                write_back=None
                if current_yours == yours
                else current_yours.decode("utf-8"),
            )
        if head.version == base.version:
            try:
                saved = save(current_yours, head.version, current_yours == yours)
            except ArtifactVersionConflict:
                head = _head(file_id, name)
                continue
            if current_yours == yours:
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
                current_yours.decode("utf-8"),
            )
        if current_yours == yours and yours_sha == _version_sha(base):
            head_writers = _writers(
                file_id, head.version - 1, head.version, chat_session_id
            )
            return Unchanged(
                head_version=head.version,
                based_on=base.version,
                head_writer=next(iter(head_writers.others), None),
                head_by_this_chat=head_writers.this_chat,
            )

        yours_text = mergeable_text(name, current_yours)
        head_bytes = _read(head.file_id)
        head_text = mergeable_text(name, head_bytes)
        if base_text is None:
            base_text = mergeable_text(name, _read(base.file_id))
            first_base_text = base_text
        if yours_text is None or head_text is None or base_text is None:
            raise Stale(name, head.version, first_base.version)
        merged = merge3(
            base_text,
            head_text,
            yours_text,
            head_label=head_label(head.version),
            yours_label=YOURS_LABEL,
        )
        if isinstance(merged, MergeConflict):
            writers = _writers(
                file_id, first_base.version, head.version, chat_session_id
            )
            return Conflict(
                head_version=head.version,
                writers=writers.others,
                by_this_chat=writers.this_chat,
                text=merged.text,
                regions=merged.regions,
            )
        merged_bytes = merged.text.encode("utf-8")
        if merged_bytes == head_bytes:
            return Unchanged(
                head_version=head.version,
                based_on=head.version,
                write_back=merged.text,
            )
        try:
            saved = save(merged_bytes, head.version, False)
        except ArtifactVersionConflict:
            base, base_text, current_yours = head, head_text, merged_bytes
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
        merged_text=merged_text,
        incoming_diff=unified_diff(
            first_base_text,
            head_text,
            f"v{first_base.version}",
            f"v{head_version}",
        ),
    )
