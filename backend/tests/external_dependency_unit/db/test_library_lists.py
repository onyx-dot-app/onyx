"""Recent, Suggested and name search: each lists only the user's own files."""

from collections.abc import Generator
from typing import TypedDict
from uuid import UUID

import pytest
from pydantic import BaseModel, ConfigDict
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from onyx.db.chat import (
    delete_chat_artifact_files,
    get_user_artifact_search_candidates,
    save_chat_artifact,
)
from onyx.db.chat_artifact_sql import search_terms
from onyx.db.library_files import record_view
from onyx.db.library_listing import list_recent, list_suggested, search_names
from onyx.db.library_roots import get_or_create_my_files_root
from onyx.db.library_types import OnConflict
from onyx.db.models import (
    ChatArtifact,
    ChatArtifactVersion,
    LibraryFolder,
    User,
)
from onyx.server.features.library.models import LibraryChild
from onyx.tools.tool_implementations.sandbox.models import (
    ArtifactById,
    ArtifactInFolder,
    LibraryListFilters,
)
from tests.external_dependency_unit.conftest import MakeTestUser

pytestmark = pytest.mark.usefixtures("tenant_context", "initialize_file_store")


class _Page(TypedDict):
    page: int
    page_size: int


_PAGE: _Page = {"page": 0, "page_size": 50}


class Drives(BaseModel):
    owner: User
    reader: User
    owner_root_id: UUID
    reader_root_id: UUID

    model_config = ConfigDict(arbitrary_types_allowed=True)


@pytest.fixture
def drives(
    db_session: Session, make_test_user: MakeTestUser
) -> Generator[Drives, None, None]:
    """An owner's and a reader's drive."""
    owner = make_test_user("library_lists_owner")
    reader = make_test_user("library_lists_reader")
    owner_root_id = get_or_create_my_files_root(db_session, owner.id).id
    reader_root_id = get_or_create_my_files_root(db_session, reader.id).id
    db_session.commit()
    root_ids = [owner_root_id, reader_root_id]
    try:
        yield Drives(
            owner=owner,
            reader=reader,
            owner_root_id=owner_root_id,
            reader_root_id=reader_root_id,
        )
    finally:
        db_session.rollback()
        # Library files have no user, so the user teardown does not delete them.
        file_ids = db_session.scalars(
            select(ChatArtifactVersion.file_id)
            .join(ChatArtifact, ChatArtifact.id == ChatArtifactVersion.artifact_id)
            .where(ChatArtifact.root_id.in_(root_ids))
        ).all()
        if file_ids:
            delete_chat_artifact_files(file_ids)
        db_session.execute(
            delete(ChatArtifact).where(ChatArtifact.root_id.in_(root_ids))
        )
        db_session.execute(delete(LibraryFolder).where(LibraryFolder.id.in_(root_ids)))
        db_session.commit()


def _save(actor: User, folder_id: UUID, name: str) -> UUID:
    saved = save_chat_artifact(
        b"content",
        name=name,
        mime_type="application/pdf",
        title=None,
        thumbnail=None,
        preview_pdf=None,
        target=ArtifactInFolder(
            folder_id=folder_id, name=name, on_conflict=OnConflict.ASK
        ),
        actor_user_id=actor.id,
    )
    assert saved.artifact_id is not None
    return saved.artifact_id


def _names(items: list[LibraryChild]) -> set[str]:
    return {item.name for item in items}


def test_search_names_finds_only_the_users_files(
    db_session: Session, drives: Drives
) -> None:
    owner, reader = drives.owner, drives.reader
    _save(owner, drives.owner_root_id, "Report one.pdf")
    _save(owner, drives.owner_root_id, "report two.pdf")
    _save(owner, drives.owner_root_id, "notes.pdf")
    _save(reader, drives.reader_root_id, "my report.pdf")

    items, total = search_names(db_session, reader, "REPORT", **_PAGE)

    assert _names(items) == {"my report.pdf"}
    assert total == 1
    owner_items, _ = search_names(db_session, owner, "report", **_PAGE)
    assert _names(owner_items) == {"Report one.pdf", "report two.pdf"}
    # LIKE wildcards in the query are literal characters.
    assert search_names(db_session, reader, "%", **_PAGE) == ([], 0)
    assert search_names(db_session, reader, "   ", **_PAGE) == ([], 0)


def test_search_by_relevance_puts_a_name_that_starts_with_the_query_first(
    db_session: Session, drives: Drives
) -> None:
    owner = drives.owner
    for name in ["a waterproof duck.md", "the pro plan.md", "Product plan.md"]:
        _save(owner, drives.owner_root_id, name)

    items, _ = search_names(db_session, owner, "pro", **_PAGE, by_relevance=True)

    # Starts with it, then a word starts with it, then any other match.
    assert [item.name for item in items] == [
        "Product plan.md",
        "the pro plan.md",
        "a waterproof duck.md",
    ]
    # The Library's search page keeps its order by name.
    items, _ = search_names(db_session, owner, "pro", **_PAGE)
    assert [item.name for item in items][0] == "a waterproof duck.md"


def test_search_names_matches_each_word_across_separators(
    db_session: Session, drives: Drives
) -> None:
    owner = drives.owner
    _save(owner, drives.owner_root_id, "duck-poem (10).txt")
    _save(owner, drives.owner_root_id, "Duck_Poem.md")
    _save(owner, drives.owner_root_id, "duck.notes.pdf")
    _save(owner, drives.owner_root_id, "goose poem.pdf")

    both = {"duck-poem (10).txt", "Duck_Poem.md"}
    for query in ("duck poem", "duck_poem", "poem duck", "DUCK-poem", " duck.poem "):
        items, total = search_names(db_session, owner, query, **_PAGE)
        assert _names(items) == both, query
        assert total == 2, query
    # A query with no word is one literal term, not a LIKE pattern; in a
    # query with words, other characters only split them.
    assert search_names(db_session, owner, "---", **_PAGE) == ([], 0)
    items, _ = search_names(db_session, owner, "duck %", **_PAGE)
    assert _names(items) == both | {"duck.notes.pdf"}


def test_the_library_search_and_the_tools_match_the_same_names(
    db_session: Session, drives: Drives
) -> None:
    """The Library's name search and library_search's name ranking take the
    same terms (`search_terms`) and the same rule."""
    owner = drives.owner
    for name in (
        "duck-poem (10).txt",
        "Duck_Poem.md",
        "duck.notes.pdf",
        "The report.pdf",
        "100%.md",
        "what's new.md",
    ):
        _save(owner, drives.owner_root_id, name)
    queries = ["duck poem", "DUCK", "the report", "the", "%", "What's", "duck %"]
    candidates = get_user_artifact_search_candidates(
        db_session,
        owner.id,
        chat_session_id=None,
        filters=LibraryListFilters(),
        artifact_ids=None,
        term_sets=[search_terms(query) for query in queries],
        limit=50,
        library_owner=owner,
        in_chat=None,
    )
    assert candidates is not None
    for index, query in enumerate(queries):
        items, _ = search_names(db_session, owner, query, **_PAGE)
        assert items, query
        assert {item.id for item in items} == {
            artifact_id for artifact_id, matched in candidates if matched[index]
        }, query


def test_recent_lists_only_the_users_files(db_session: Session, drives: Drives) -> None:
    owner, reader = drives.owner, drives.reader
    other = _save(owner, drives.owner_root_id, "other.pdf")
    _save(reader, drives.reader_root_id, "saved.pdf")
    # A view of another user's file is not listed.
    record_view(db_session, reader.id, other)
    db_session.commit()

    items, total = list_recent(db_session, reader, **_PAGE)

    assert _names(items) == {"saved.pdf"}
    assert total == 1


def test_suggested_onyx_changes_first_then_own(
    db_session: Session, drives: Drives
) -> None:
    owner, reader = drives.owner, drives.reader
    not_mine = _save(owner, drives.owner_root_id, "not_mine.pdf")
    own = _save(reader, drives.reader_root_id, "own.pdf")
    by_onyx = _save(reader, drives.reader_root_id, "onyx.pdf")
    db_session.execute(
        update(ChatArtifactVersion)
        .where(ChatArtifactVersion.artifact_id.in_([by_onyx, not_mine]))
        .values(created_by_user_id=None)
    )
    db_session.commit()

    items = list_suggested(db_session, reader)
    assert [item.id for item in items] == [by_onyx, own]
    assert items[0].newest_made_by_onyx
    assert [crumb.name for crumb in items[0].location] == ["My files"]

    # A new version by the user is not Onyx's change.
    save_chat_artifact(
        b"changed",
        name="onyx.pdf",
        mime_type="application/pdf",
        title=None,
        thumbnail=None,
        preview_pdf=None,
        target=ArtifactById(artifact_id=by_onyx),
        actor_user_id=reader.id,
    )
    db_session.expire_all()
    items = list_suggested(db_session, reader)
    assert [item.id for item in items] == [by_onyx, own]
    assert not items[0].newest_made_by_onyx
    assert items[0].newest_version == 2
    assert [item.id for item in list_suggested(db_session, owner)] == [not_mine]
