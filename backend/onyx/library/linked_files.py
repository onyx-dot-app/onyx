"""Library files that a chat links with `@` mentions.

A message records each picked file (`RecordedFileMention`). The chat stays
linked to every file that a message of its branch picked: each turn that uses
the sandbox copies the file's newest version into the working directory
(sandbox/file_copies.py:TurnFileCopies), and the model gets a
`<library_file>` message after the picking message (chat/models.py)."""

from collections.abc import Collection, Iterable, Sequence
from uuid import UUID

from sqlalchemy.orm import Session

from onyx.chat.mention_models import (
    FileMention,
    Mention,
    RecordedFileMention,
    RecordedMention,
)
from onyx.db.chat import get_user_published_file


def mentionable_library_files(
    user_id: UUID,
    picks: Collection[Collection[Mention]],
    db_session: Session,
) -> dict[UUID, RecordedFileMention]:
    """The records that file picks accept: the picked Library files that the
    user can read, by id. Reads nothing when no message picked a file."""
    records: dict[UUID, RecordedFileMention] = {}
    for mentions in picks:
        for mention in mentions:
            if (
                not isinstance(mention, FileMention)
                or mention.library_file_id in records
            ):
                continue
            file = get_user_published_file(
                db_session, user_id, artifact_id=mention.library_file_id
            )
            if file is not None:
                records[file.library_file_id] = RecordedFileMention(
                    library_file_id=file.library_file_id,
                    name=file.file_name,
                    uploaded=bool(file.uploaded),
                )
    return records


def linked_library_files(
    branch: Iterable[Sequence[RecordedMention]],
) -> list[RecordedFileMention]:
    """The files that the messages of a branch picked, each once, in the
    order they were first picked."""
    linked: dict[UUID, RecordedFileMention] = {}
    for mentions in branch:
        for mention in mentions:
            if isinstance(mention, RecordedFileMention):
                linked.setdefault(mention.library_file_id, mention)
    return list(linked.values())
