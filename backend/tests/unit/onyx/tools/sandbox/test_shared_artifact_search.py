"""The agent reaches an artifact that is shared with its user: a search finds
it and a read gives its newest version, only while the database has the
share, and no other operation reaches it."""

from collections.abc import Collection, Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.sql.elements import ClauseElement

from onyx.db import chat, hosted_page
from onyx.file_store.models import ArtifactText
from onyx.llm.cancellation import CancellationSignal
from onyx.tools.models import ToolCallException
from onyx.tools.tool_implementations.sandbox import artifact_operations
from onyx.tools.tool_implementations.sandbox.models import (
    LibraryListFilters,
    LibraryReadArguments,
    LibrarySearchArguments,
    LibrarySearchHit,
    ListedArtifact,
    ManageLibraryArguments,
    shared_artifact_url,
)

_OWNER_EMAIL = "owner@example.com"


def _sql(statement: ClauseElement) -> str:
    return " ".join(str(statement.compile(dialect=postgresql.dialect())).split())


def _shared_file(artifact_id: UUID) -> ListedArtifact:
    return ListedArtifact(
        library_file_id=artifact_id,
        file_id="newest",
        version_number=3,
        latest_version_number=3,
        file_name="plan.html",
        title="Plan",
        artifact_type="other",
        mime_type="text/html",
        file_size_bytes=10,
        created_at=datetime.now(timezone.utc),
        modified_at=datetime.now(timezone.utc),
        chat_id=None,
        chat_title=None,
        path="plan.html",
        url=shared_artifact_url(artifact_id),
        shared_by=_OWNER_EMAIL,
    )


@contextmanager
def _session() -> Iterator[MagicMock]:
    yield MagicMock()


def _shares(monkeypatch: pytest.MonkeyPatch, *reads: list[UUID]) -> None:
    """What each read of the user's shares gives, in order. The last one
    repeats."""
    left = list(reads)

    def shared(_db_session: object, _user_id: object) -> list[UUID]:
        return left.pop(0) if len(left) > 1 else left[0]

    monkeypatch.setattr(
        artifact_operations, "get_session_with_current_tenant", _session
    )
    monkeypatch.setattr(artifact_operations, "get_shared_page_ids", shared)


def _found_while_shared(monkeypatch: pytest.MonkeyPatch, artifact_id: UUID) -> None:
    """The database lookups give the artifact only for a call that has its
    share."""

    def candidates(
        *_args: object, shared_page_ids: Collection[UUID] = (), **_kwargs: object
    ) -> list[tuple[UUID, tuple[bool, ...]]]:
        return [(artifact_id, (True,))] if artifact_id in shared_page_ids else []

    def by_id(
        *_args: object, shared_page_ids: Collection[UUID] = (), **_kwargs: object
    ) -> dict[UUID, tuple[ListedArtifact, bool]]:
        if artifact_id not in shared_page_ids:
            return {}
        return {artifact_id: (_shared_file(artifact_id), True)}

    def one(
        *_args: object, shared_page_ids: Collection[UUID] = (), **_kwargs: object
    ) -> ListedArtifact | None:
        return _shared_file(artifact_id) if artifact_id in shared_page_ids else None

    monkeypatch.setattr(
        artifact_operations, "get_user_artifact_search_candidates", candidates
    )
    monkeypatch.setattr(artifact_operations, "get_user_published_files_by_id", by_id)
    monkeypatch.setattr(artifact_operations, "get_user_published_file", one)


def _search(title_only: bool = True) -> LibrarySearchArguments:
    return LibrarySearchArguments.model_validate(
        {"search_query": [{"q": "plan", "search_title_only": title_only}]}
    )


def test_no_page_is_shared_while_hosted_pages_are_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(hosted_page, "load_hosted_pages_enabled", lambda: False)
    db_session = MagicMock()

    assert hosted_page.get_shared_page_ids(db_session, uuid4()) == []
    db_session.scalars.assert_not_called()


@pytest.mark.parametrize("group_shares_apply", [True, False])
def test_a_group_share_counts_only_while_the_tier_allows_it(
    monkeypatch: pytest.MonkeyPatch, group_shares_apply: bool
) -> None:
    monkeypatch.setattr(hosted_page, "load_hosted_pages_enabled", lambda: True)
    monkeypatch.setattr(hosted_page, "_group_shares_apply", lambda: group_shares_apply)
    db_session = MagicMock()
    db_session.scalars.return_value = []

    hosted_page.get_shared_page_ids(db_session, uuid4())

    sql = _sql(db_session.scalars.call_args.args[0])
    assert "hosted_page__user.user_id = " in sql
    assert ("user__user_group.user_id = " in sql) is group_shares_apply
    assert ("WHERE false" in sql) is not group_shares_apply


def test_community_has_no_group_shares() -> None:
    assert hosted_page.group_shares_apply() is False


def test_only_a_given_share_reaches_an_artifact_of_another_user() -> None:
    user_id, shared_id = uuid4(), uuid4()
    own = "chat_artifact.user_id = %(user_id_1)s::UUID AND chat_session.user_id = "

    own_only = _sql(chat._reachable_artifact(user_id, []))
    with_shared = _sql(chat._reachable_artifact(user_id, [shared_id]))

    assert own_only.startswith(own) and " OR " not in own_only
    assert with_shared.startswith(own)
    assert with_shared.endswith(
        " OR chat_artifact.id IN (__[POSTCOMPILE_id_1]) "
        "AND chat_artifact.user_id != %(user_id_3)s::UUID "
        "AND chat_session.deleted IS false"
    )


def test_a_shared_file_never_matches_by_its_owners_chat_title() -> None:
    db_session = MagicMock()
    db_session.execute.return_value = []

    chat.get_user_artifact_search_candidates(
        db_session,
        uuid4(),
        chat_session_id=None,
        filters=LibraryListFilters(),
        artifact_ids=None,
        term_sets=[["plan"]],
        limit=5,
        shared_page_ids=[uuid4()],
    )

    sql = _sql(db_session.execute.call_args.args[0])
    assert "chat_session.description END ILIKE" in sql
    assert "chat_session.description ILIKE" not in sql


def _row(shared_by: str | None, version: int, latest_version: int) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid4(),
        file_id="file",
        version=version,
        latest_version=latest_version,
        name="plan.html",
        title=None,
        file_type="text/html",
        file_size=10,
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
        chat_session_id=None if shared_by else uuid4(),
        description=None if shared_by else "chat",
        path="plan.html",
        shared_by=shared_by,
    )


def test_a_shared_artifact_gives_only_its_newest_version() -> None:
    db_session = MagicMock()
    row = db_session.execute.return_value.one_or_none

    row.return_value = _row(_OWNER_EMAIL, version=2, latest_version=3)
    assert (
        chat.get_user_published_file(
            db_session, uuid4(), file_id="file", shared_page_ids=[uuid4()]
        )
        is None
    )

    newest = row.return_value = _row(_OWNER_EMAIL, version=3, latest_version=3)
    file = chat.get_user_published_file(
        db_session, uuid4(), artifact_id=newest.id, shared_page_ids=[newest.id]
    )
    assert file is not None
    assert file.shared_by == _OWNER_EMAIL
    assert file.chat_id is None and file.chat_title is None
    assert file.url == shared_artifact_url(newest.id)
    assert '"shared_by":"owner@example.com"' in file.model_dump_json()

    row.return_value = _row(None, version=2, latest_version=3)
    own = chat.get_user_published_file(db_session, uuid4(), file_id="file")
    assert own is not None and own.version_number == 2
    assert "shared_by" not in own.model_dump_json()


def test_a_lookup_without_shares_asks_for_the_users_own_files_only() -> None:
    db_session = MagicMock()
    db_session.execute.return_value.one_or_none.return_value = None

    chat.get_user_published_file(db_session, uuid4(), artifact_id=uuid4())

    assert " OR " not in _sql(db_session.execute.call_args.args[0])


def test_a_search_finds_a_shared_artifact_and_names_its_owner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    artifact_id = uuid4()
    _shares(monkeypatch, [artifact_id])
    _found_while_shared(monkeypatch, artifact_id)

    found = artifact_operations.search_artifacts(
        uuid4(), CancellationSignal(), _search()
    )

    (hit,) = found.results
    assert hit.file.library_file_id == artifact_id
    assert hit.file.shared_by == _OWNER_EMAIL


def test_a_share_that_ends_during_a_search_gives_no_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The candidates and the index can still have the file. The second read
    of the shares, before the results, does not."""
    artifact_id = uuid4()
    _shares(monkeypatch, [artifact_id], [])
    _found_while_shared(monkeypatch, artifact_id)
    chunk = MagicMock()
    chunk.document_id = str(artifact_id)
    for name in ("get_current_search_settings", "get_default_document_index"):
        monkeypatch.setattr(artifact_operations, name, MagicMock())
    monkeypatch.setattr(artifact_operations, "EmbeddingModel", MagicMock())
    monkeypatch.setattr(artifact_operations, "search_chunks", lambda *_args: [chunk])

    found = artifact_operations.search_artifacts(
        uuid4(), CancellationSignal(), _search(title_only=False)
    )

    assert found.results == []


def _search_with_a_stale_index(
    monkeypatch: pytest.MonkeyPatch, file: ListedArtifact, name_matched: bool
) -> list[LibrarySearchHit]:
    """The results of a content search for `file`, whose newest version is
    not indexed while the index has a chunk of its previous version."""
    artifact_id = file.library_file_id
    _shares(monkeypatch, [artifact_id])
    monkeypatch.setattr(
        artifact_operations,
        "get_user_artifact_search_candidates",
        lambda *_args, **_kwargs: [(artifact_id, (name_matched,))],
    )
    monkeypatch.setattr(
        artifact_operations,
        "get_user_published_files_by_id",
        lambda *_args, **_kwargs: {artifact_id: (file, False)},
    )
    chunk = MagicMock()
    chunk.document_id = str(artifact_id)
    chunk.match_highlights = []
    chunk.content = "the plan of the previous version"
    for name in ("get_current_search_settings", "get_default_document_index"):
        monkeypatch.setattr(artifact_operations, name, MagicMock())
    monkeypatch.setattr(artifact_operations, "EmbeddingModel", MagicMock())
    monkeypatch.setattr(artifact_operations, "search_chunks", lambda *_args: [chunk])

    return artifact_operations.search_artifacts(
        uuid4(), CancellationSignal(), _search(title_only=False)
    ).results


def test_a_shared_artifact_that_is_not_indexed_gives_no_snippet(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (hit,) = _search_with_a_stale_index(
        monkeypatch, _shared_file(uuid4()), name_matched=True
    )

    assert hit.content_indexed is False
    assert not hit.snippets


def test_stale_content_alone_does_not_find_a_shared_artifact(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert (
        _search_with_a_stale_index(
            monkeypatch, _shared_file(uuid4()), name_matched=False
        )
        == []
    )


def test_stale_content_still_finds_an_own_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    own = _shared_file(uuid4()).model_copy(update={"shared_by": None})

    (hit,) = _search_with_a_stale_index(monkeypatch, own, name_matched=False)

    assert hit.snippets == ["the plan of the previous version"]


def test_a_search_without_a_share_finds_nothing_of_another_user(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _shares(monkeypatch, [])
    _found_while_shared(monkeypatch, uuid4())

    found = artifact_operations.search_artifacts(
        uuid4(), CancellationSignal(), _search()
    )

    assert found.results == []


def test_without_a_search_index_a_shared_artifact_matches_by_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    artifact_id = uuid4()
    _shares(monkeypatch, [artifact_id])
    _found_while_shared(monkeypatch, artifact_id)
    monkeypatch.setattr(artifact_operations, "DISABLE_VECTOR_DB", True)
    search_chunks = MagicMock()
    monkeypatch.setattr(artifact_operations, "search_chunks", search_chunks)

    found = artifact_operations.search_artifacts(
        uuid4(), CancellationSignal(), _search(title_only=False)
    )

    assert [hit.file.shared_by for hit in found.results] == [_OWNER_EMAIL]
    assert found.content_search == "unavailable"
    search_chunks.assert_not_called()


def test_a_read_gives_a_shared_artifact_only_while_it_is_shared(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    artifact_id = uuid4()
    _shares(monkeypatch, [artifact_id], [])
    _found_while_shared(monkeypatch, artifact_id)
    monkeypatch.setattr(
        artifact_operations,
        "get_or_extract_artifact_text",
        lambda *_args: ArtifactText(
            pages=["shared text\n"], paged=False, truncated=False
        ),
    )
    arguments = LibraryReadArguments.model_validate(
        {"read": [{"library_file_id": str(artifact_id)}]}
    )

    read = artifact_operations.read(uuid4(), arguments)
    assert "shared text" in read.items[0].text
    assert read.items[0].file.shared_by == _OWNER_EMAIL

    with pytest.raises(ToolCallException, match="No published file"):
        artifact_operations.read(uuid4(), arguments)


def test_no_change_reaches_a_shared_artifact(monkeypatch: pytest.MonkeyPatch) -> None:
    artifact_id = uuid4()
    _shares(monkeypatch, [artifact_id])
    _found_while_shared(monkeypatch, artifact_id)
    target = {"library_file_id": str(artifact_id)}

    with pytest.raises(ToolCallException) as error:
        artifact_operations.manage(
            uuid4(),
            CancellationSignal(),
            ManageLibraryArguments.model_validate(
                {
                    "operations": [
                        {"operation": "rename", "target": target, "new_name": "x.html"},
                        {"operation": "delete", "target": target},
                        {"operation": "restore_version", "version_number": 1} | target,
                        {"operation": "update", "file_uri": {"file_id": "newest"}}
                        | target,
                    ]
                }
            ),
            conflict_message=str,
        )

    assert error.value.llm_facing_message.count("No published file") == 4
