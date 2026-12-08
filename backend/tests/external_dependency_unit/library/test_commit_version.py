"""`library/commit.py:commit_version` against Postgres and the file store:
each result kind, a lost compare that merges again, and 16 concurrent
commits of one file."""

import contextvars
import threading
from typing import Any
from unittest.mock import patch
from uuid import UUID

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.db import chat as chat_db
from onyx.db.chat import create_chat_session, save_chat_artifact
from onyx.db.models import ChatArtifactVersion, User
from onyx.file_store.file_store import get_default_file_store
from onyx.library import commit
from onyx.library.commit import (
    CommitBusy,
    Conflict,
    Merged,
    Saved,
    Stale,
    Unchanged,
    commit_version,
)
from onyx.library.models import (
    ArtifactAtPath,
    KeptTitle,
    PublishedFile,
)
from onyx.server.features.sandbox.models import session_workspace
from tests.external_dependency_unit.conftest import MakeTestUser

pytestmark = pytest.mark.usefixtures("tenant_context", "initialize_file_store")

BASE = "".join(f"line {n}\n" for n in range(1, 21))


@pytest.fixture
def user(make_test_user: MakeTestUser) -> User:
    return make_test_user("library_commit")


def _chat(db_session: Session, user: User, title: str) -> UUID:
    return create_chat_session(
        db_session, title, user.id, persona_id=DEFAULT_PERSONA_ID
    ).id


def _new_file(chat: UUID, name: str, data: bytes) -> PublishedFile:
    return save_chat_artifact(
        data,
        name=name,
        mime_type="text/markdown",
        title=None,
        thumbnail=None,
        preview_pdf=None,
        target=ArtifactAtPath(
            chat_session_id=chat, path=f"{session_workspace(chat)}/{name}"
        ),
    )


def _commit(
    file: PublishedFile,
    base: int | None,
    yours: str | bytes,
    chat: UUID,
    user: User,
    name: str = "plan.md",
) -> Saved | Merged | Unchanged | Conflict | Stale:
    assert file.artifact_id is not None
    return commit_version(
        file.artifact_id,
        base,
        yours.encode() if isinstance(yours, str) else yours,
        name=name,
        mime_type="text/markdown",
        title=KeptTitle.NEWEST,
        chat_session_id=chat,
        user_id=user.id,
        reason=None,
    )


def _text(stored_file_id: str) -> str:
    return get_default_file_store().read_file(stored_file_id, mode="b").read().decode()


def _edit(text: str, line: int, new: str) -> str:
    lines = text.splitlines(keepends=True)
    lines[line - 1] = new + "\n"
    return "".join(lines)


def test_each_result_kind(db_session: Session, user: User) -> None:
    chat_a = _chat(db_session, user, "Q3 notes")
    chat_b = _chat(db_session, user, "Drafts")
    v1 = _new_file(chat_a, "plan.md", BASE.encode())

    saved = _commit(v1, 1, _edit(BASE, 1, "a"), chat_a, user)
    assert isinstance(saved, Saved) and saved.file.version == 2
    v2_text = _edit(BASE, 1, "a")

    # B edits line 20 of v1 while A saved v2: a clean merge into v3 that
    # records B as its writer.
    merged = _commit(v1, 1, _edit(BASE, 20, "b"), chat_b, user)
    assert isinstance(merged, Merged)
    assert merged.file.version == 3 and merged.merged_with == [2]
    assert merged.writers == ["Q3 notes"]
    assert merged.write_back == _edit(v2_text, 20, "b")
    assert _text(merged.file.file_id) == merged.write_back
    assert "-line 1\n+a\n" in merged.incoming_diff
    db_session.expire_all()
    assert (
        db_session.get_one(ChatArtifactVersion, (v1.artifact_id, 3)).chat_session_id
        == chat_b
    )

    # The copy is the head: nothing to save, and the copy is now based on it.
    same = _commit(v1, 1, merged.write_back, chat_a, user)
    v3_file_id = merged.file.file_id
    assert same == Unchanged(head_version=3, head_file_id=v3_file_id, based_on=3)
    # The copy is its base while others moved on.
    behind = _commit(v1, 2, v2_text, chat_a, user)
    assert behind == Unchanged(
        head_version=3, head_file_id=v3_file_id, based_on=2, head_writer="Drafts"
    )
    # The copy's change is already in the head.
    already = _commit(v1, 1, _edit(BASE, 1, "a"), chat_a, user)
    assert isinstance(already, Unchanged)
    assert (already.based_on, already.write_back) == (3, merged.write_back)

    # Both sides changed line 1.
    conflict = _commit(v1, 1, _edit(BASE, 1, "c"), chat_b, user)
    assert isinstance(conflict, Conflict) and conflict.head_version == 3
    # B wrote v3 itself: only A's chat is named.
    assert (conflict.writers, conflict.by_this_chat) == (["Q3 notes"], True)
    assert conflict.head_file_id == v3_file_id
    assert conflict.write_back.startswith(
        "<<<<<<< library v3\na\n=======\nc\n>>>>>>> your copy\n"
    )
    assert [(r.start_line, r.end_line) for r in conflict.regions] == [(1, 5)]
    # Nothing was saved.
    db_session.expire_all()
    assert (
        db_session.scalar(
            select(ChatArtifactVersion.version)
            .where(ChatArtifactVersion.artifact_id == v1.artifact_id)
            .order_by(ChatArtifactVersion.version.desc())
            .limit(1)
        )
        == 3
    )

    # No base: a deliberate overwrite of the head.
    overwrite = _commit(v1, None, "fresh\n", chat_a, user)
    assert isinstance(overwrite, Saved) and overwrite.file.version == 4


def test_a_binary_file_with_a_newer_version_is_stale(
    db_session: Session, user: User
) -> None:
    chat = _chat(db_session, user, "Decks")
    v1 = _new_file(chat, "deck.pptx", b"\x00\x01binary v1")
    assert isinstance(_commit(v1, 1, b"\x00\x01v2", chat, user, "deck.pptx"), Saved)
    stale = _commit(v1, 1, b"\x00\x01mine", chat, user, "deck.pptx")
    assert isinstance(stale, Stale)
    assert (stale.head_version, stale.base_version) == (2, 1)


def test_a_lost_compare_merges_again_with_the_old_head_as_base(
    db_session: Session, user: User
) -> None:
    """Another chat saves between this commit's read and its save; the
    commit merges again and keeps both changes."""
    chat = _chat(db_session, user, "Race")
    v1 = _new_file(chat, "plan.md", BASE.encode())
    real_save = chat_db.save_chat_artifact
    calls = 0

    def save_after_a_rival(content: bytes, **kwargs: Any) -> PublishedFile:
        nonlocal calls
        calls += 1
        if calls == 1:
            # The rival commits first, from v1.
            real_save(
                _edit(BASE, 10, "rival").encode(),
                name="plan.md",
                mime_type="text/markdown",
                title=None,
                thumbnail=None,
                preview_pdf=None,
                target=ArtifactAtPath(
                    chat_session_id=chat,
                    path=f"{session_workspace(chat)}/plan.md",
                ),
            )
        return real_save(content, **kwargs)

    with patch.object(commit, "save_chat_artifact", save_after_a_rival):
        result = _commit(v1, 1, _edit(BASE, 2, "mine"), chat, user)
    assert calls == 2
    assert isinstance(result, Merged)
    assert result.file.version == 3 and result.merged_with == [2]
    assert result.write_back == _edit(_edit(BASE, 10, "rival"), 2, "mine")


def _rival_saves_first(chat: UUID, every_time: bool) -> tuple[Any, list[int]]:
    """A save_chat_artifact that lets another chat save a version first, on
    the first call or on every call, and counts the calls."""
    real_save = chat_db.save_chat_artifact
    calls: list[int] = []

    def save(content: bytes, **kwargs: Any) -> PublishedFile:
        calls.append(len(calls) + 1)
        if every_time or len(calls) == 1:
            real_save(
                f"rival {len(calls)}\n".encode(),
                name="plan.md",
                mime_type="text/markdown",
                title=None,
                thumbnail=None,
                preview_pdf=None,
                target=ArtifactAtPath(
                    chat_session_id=chat,
                    path=f"{session_workspace(chat)}/plan.md",
                ),
            )
        return real_save(content, **kwargs)

    return save, calls


def test_a_commit_that_loses_every_compare_is_busy_and_saves_nothing(
    db_session: Session, user: User
) -> None:
    chat = _chat(db_session, user, "Busy")
    v1 = _new_file(chat, "plan.md", BASE.encode())
    save, calls = _rival_saves_first(chat, every_time=True)
    with patch.object(commit, "save_chat_artifact", save):
        with pytest.raises(CommitBusy) as busy:
            _commit(v1, None, "mine\n", chat, user)
    assert str(busy.value) == (
        "Not saved: other chats kept changing plan.md. Publish again."
    )
    assert len(calls) == commit.COMMIT_MAX_ATTEMPTS
    db_session.expire_all()
    texts = [
        _text(file_id)
        for file_id in db_session.scalars(
            select(ChatArtifactVersion.file_id).where(
                ChatArtifactVersion.artifact_id == v1.artifact_id
            )
        )
    ]
    assert "mine\n" not in texts and len(texts) == 1 + commit.COMMIT_MAX_ATTEMPTS


def test_a_forced_save_that_lost_a_compare_keeps_its_preview(
    db_session: Session, user: User
) -> None:
    """The retry after a lost compare saves the whole preview PDF again,
    not the stream that the first try read to its end."""
    chat = _chat(db_session, user, "Decks")
    v1 = _new_file(chat, "plan.md", BASE.encode())
    preview = b"%PDF-1.4 the preview"
    save, calls = _rival_saves_first(chat, every_time=False)
    with patch.object(commit, "save_chat_artifact", save):
        assert v1.artifact_id is not None
        result = commit_version(
            v1.artifact_id,
            None,
            b"mine\n",
            name="plan.md",
            mime_type="text/markdown",
            title=KeptTitle.NEWEST,
            chat_session_id=chat,
            user_id=user.id,
            reason=None,
            preview_pdf=preview,
        )
    assert len(calls) == 2
    assert isinstance(result, Saved) and result.file.version == 3
    db_session.expire_all()
    version = db_session.get_one(ChatArtifactVersion, (v1.artifact_id, 3))
    assert version.preview_file_id is not None
    assert (
        get_default_file_store().read_file(version.preview_file_id, mode="b").read()
        == preview
    )


def test_sixteen_concurrent_commits_write_each_version_once_and_lose_no_text(
    db_session: Session, user: User
) -> None:
    chat = _chat(db_session, user, "Crowd")
    v1 = _new_file(chat, "plan.md", BASE.encode())
    results: list[Saved | Merged] = []
    errors: list[BaseException] = []
    start = threading.Barrier(16)

    def writer(line: int) -> None:
        try:
            start.wait()
            # A caller publishes again after CommitBusy, as the tool text asks.
            while True:
                try:
                    result = _commit(
                        v1, 1, _edit(BASE, line, f"edit {line}"), chat, user
                    )
                    break
                except CommitBusy:
                    continue
            assert isinstance(result, Saved | Merged), result
            results.append(result)
        except BaseException as error:
            errors.append(error)

    threads = [
        threading.Thread(target=contextvars.copy_context().run, args=(writer, line))
        for line in range(2, 18)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=120)
    assert not errors, errors
    assert sorted(result.file.version or 0 for result in results) == list(range(2, 18))
    db_session.expire_all()
    versions = db_session.scalars(
        select(ChatArtifactVersion.version)
        .where(ChatArtifactVersion.artifact_id == v1.artifact_id)
        .order_by(ChatArtifactVersion.version)
    ).all()
    assert versions == list(range(1, 18))
    newest = db_session.get_one(ChatArtifactVersion, (v1.artifact_id, 17))
    final = _text(newest.file_id)
    expected = BASE
    for line in range(2, 18):
        expected = _edit(expected, line, f"edit {line}")
    assert final == expected
