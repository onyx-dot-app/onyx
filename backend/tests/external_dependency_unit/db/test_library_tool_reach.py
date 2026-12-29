"""Which files the tools reach by ID: the chat files of the calling chat,
and each file in the user's own My files. A chat file of another chat of the
same user and a file of another user are not reached, and the error does not
tell them apart from a file that does not exist."""

import posixpath
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from functools import partial
from typing import Literal
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.configs import app_configs
from onyx.configs.app_configs import WEB_DOMAIN
from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.db.chat import (
    get_user_published_file,
    get_user_published_files_by_id,
    save_chat_artifact,
)
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.library_access import library_findable
from onyx.db.library_files import save_chat_file_to_library
from onyx.db.library_folders import create_folder, move_items
from onyx.db.library_names import effective_file_name
from onyx.db.library_roots import get_or_create_my_files_root
from onyx.db.library_types import ItemKind, LibraryItemRef
from onyx.db.library_versions import list_versions
from onyx.db.models import ChatArtifact, ChatSession, User
from onyx.library.collab import submit as submit_module
from onyx.llm.cancellation import CancellationSignal
from onyx.server.features.sandbox.models import session_workspace
from onyx.tools.models import ToolCallException
from onyx.tools.tool_implementations.sandbox import artifact_operations
from onyx.tools.tool_implementations.sandbox.artifact_operations import NO_REACH
from onyx.tools.tool_implementations.sandbox.errors import tool_error
from onyx.tools.tool_implementations.sandbox.models import (
    ArtifactAtPath,
    ArtifactFileReference,
    ArtifactList,
    ArtifactsFound,
    ArtifactsRead,
    ForcedReplaceArguments,
    LibraryCreateLibraryFileArguments,
    LibraryEditArguments,
    LibraryFindArguments,
    LibraryListArguments,
    LibraryListFilters,
    LibraryPrepareMaterializeArguments,
    LibraryReadArguments,
    LibraryReplaceLibraryFileArguments,
    LibraryRequest,
    LibrarySearchArguments,
    LibrarySearchResult,
    ListedArtifact,
    ManageLibraryArguments,
    ManageResults,
    artifact_url,
)
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.db.library_coedit_helpers import (
    CoeditFile,
    coedit_file,
)

pytestmark = pytest.mark.usefixtures("tenant_context", "initialize_file_store")

_CHAT_TITLE = "Owner chat"
_FILE = "file"
_MISSING = "missing"

# What each kind of tool looks up with: read and copy, the writes, and the
# lookup that keeps the rule of the user's own chat files.
Verb = Literal["read", "change"] | None
_READ: Verb = "read"
_WRITE: Verb = "change"
_OWN_ONLY: Verb = None
_KINDS = (_READ, _WRITE, _OWN_ONLY)

# relation -> the results for _KINDS.
_ALL_MISSING = (_MISSING, _MISSING, _MISSING)
_EXPECTED: dict[str, tuple[str, str, str]] = {
    "own": (_FILE, _FILE, _FILE),
    # The user's chat file, from another chat of the user.
    "own_other_chat": _ALL_MISSING,
    # A file that the user uploaded: no chat published it.
    "own_upload": (_FILE, _FILE, _MISSING),
    # A file in another user's My files.
    "other": _ALL_MISSING,
    # The other user's chat, which has a title, published the file.
    "other_titled_chat": _ALL_MISSING,
    "no_file": _ALL_MISSING,
}


def _publish_in_chat(
    file: CoeditFile, name: str = "report.md", chat_id: UUID | None = None
) -> UUID:
    """A chat file that the owner's chat `chat_id` (default: the file's chat)
    published at the chat path `name`."""
    chat_id = chat_id or file.chat_id
    saved = save_chat_artifact(
        b"own text",
        name=posixpath.basename(name),
        mime_type="text/markdown",
        title=None,
        thumbnail=None,
        preview_pdf=None,
        target=ArtifactAtPath(
            chat_session_id=chat_id,
            path=posixpath.join(session_workspace(chat_id), name),
        ),
        actor_user_id=None,
    )
    assert saved.artifact_id is not None
    return saved.artifact_id


@contextmanager
def _case(
    db_session: Session, make_test_user: MakeTestUser, relation: str
) -> Generator[tuple[User, UUID, User], None, None]:
    """The caller, the file ID that the caller names, and the file's owner."""
    caller = make_test_user("tool_reach_caller")
    owner = caller if relation.startswith("own") else make_test_user("tool_reach_owner")
    with coedit_file(db_session, owner) as file:
        if relation == "other_titled_chat":
            chat = db_session.get(ChatSession, file.chat_id)
            assert chat is not None
            chat.description = _CHAT_TITLE
            db_session.commit()
            file_id = _publish_in_chat(file, "out/report.md")
        elif owner is caller and relation != "own_upload":
            file_id = _publish_in_chat(file)
        else:
            file_id = file.file_id
        if relation.endswith("_inactive"):
            caller.is_active = False
            db_session.commit()
        yield caller, uuid4() if relation == "no_file" else file_id, owner


def _calling_chat(
    db_session: Session, user: User, relation: str, file_id: UUID
) -> UUID:
    """The chat that calls the tools: the file's own chat for the user's chat
    file, else another chat of the user."""
    if relation == "own":
        chat_id = db_session.scalar(
            select(ChatArtifact.chat_session_id).where(ChatArtifact.id == file_id)
        )
        assert chat_id is not None
        return chat_id
    chat = ChatSession(id=uuid4(), user_id=user.id, persona_id=DEFAULT_PERSONA_ID)
    db_session.add(chat)
    db_session.commit()
    return chat.id


def _missing_text(verb: Verb, file_id: UUID | str) -> str:
    if verb is None:
        return f"No published file {file_id} in your chats"
    return f"No file {file_id} that you can {verb}"


@pytest.mark.parametrize("relation", list(_EXPECTED))
def test_reach_matrix(
    db_session: Session,
    make_test_user: MakeTestUser,
    relation: str,
) -> None:
    case_relation = "own" if relation == "own_other_chat" else relation
    with _case(db_session, make_test_user, case_relation) as (caller, file_id, owner):
        own = owner is caller and relation == "own"
        in_chat = _calling_chat(db_session, caller, relation, file_id)
        for verb, expected in zip(_KINDS, _EXPECTED[relation], strict=True):
            cell = f"{relation} verb={verb}"
            reference = ArtifactFileReference(library_file_id=file_id)
            try:
                file = (
                    artifact_operations._writable_file(
                        db_session, caller.id, reference, in_chat=in_chat
                    )
                    if verb is _WRITE
                    else artifact_operations._published_file(
                        db_session, caller.id, reference, verb, in_chat=in_chat
                    )
                )
            except ToolCallException as error:
                message = error.llm_facing_message
                assert owner.email not in message, cell
                # One text for a file that does not exist and for a file of
                # another user: it has only the ID that the call gave.
                assert expected == _MISSING, f"{cell}: {message}"
                assert message == _missing_text(verb, file_id), cell
                continue
            assert expected == _FILE, cell
            assert file.library_file_id == file_id
            assert file.own is own, cell
            shown = file.model_dump_json()
            assert '"own"' not in shown
            if own:
                assert file.path == "report.md"
                assert file.chat_id is not None
            else:
                # An upload has no chat and no chat path.
                assert (file.chat_id, file.chat_title) == (None, None), cell
                assert file.path == file.file_name, cell


def test_a_version_file_id_follows_the_same_rule(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    with _case(db_session, make_test_user, "own_upload") as (caller, file_id, _o):
        lookup = partial(
            artifact_operations._published_file, db_session, caller.id, in_chat=None
        )
        stored = lookup(
            ArtifactFileReference(library_file_id=file_id, version_number=1), "read"
        ).file_id
        by_file_id = ArtifactFileReference(file_id=stored)
        for verb in ("read", "change"):
            assert lookup(by_file_id, verb).library_file_id == file_id
        # An upload is not a file of the user's chats.
        with pytest.raises(ToolCallException, match="^No "):
            lookup(by_file_id, None)
        with pytest.raises(ToolCallException, match="its newest is 1"):
            lookup(
                ArtifactFileReference(library_file_id=file_id, version_number=7),
                "read",
            )


class _Tools:
    """The Library tools of one user, as `run_operation` runs them. The VM
    start is a tool error, so a copy or a publish that passes the lookup
    stops there."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, user: User) -> None:
        self.turn = MagicMock()
        self.turn.user_id = user.id
        # A turn's chat exists: the tools record the files it works with.
        with get_session_with_current_tenant() as db_session:
            chat = ChatSession(
                id=uuid4(), user_id=user.id, persona_id=DEFAULT_PERSONA_ID
            )
            db_session.add(chat)
            db_session.commit()
            self.turn.chat_session_id = chat.id
        self.turn.can_ask = True
        self.turn.start_call.side_effect = tool_error("the VM started")
        monkeypatch.setattr(
            artifact_operations, "send_chat_artifact_index_tasks", lambda _ids: None
        )

    def run(self, model: type[BaseModel], arguments: Mapping[str, object]) -> str:
        request = model.model_validate(arguments)
        assert isinstance(request, LibraryRequest)
        return artifact_operations.run_operation(
            self.turn, CancellationSignal(), request, conflict_message=str
        ).content

    def error(self, model: type[BaseModel], arguments: Mapping[str, object]) -> str:
        with pytest.raises(ToolCallException) as raised:
            self.run(model, arguments)
        message = raised.value.llm_facing_message
        return message.removeprefix("No operation succeeded:\n- ").removeprefix(
            "No file was copied:\n- "
        )


_TITLE_SEARCH = {"search_query": [{"q": "notes", "search_title_only": True}]}


def test_tools_on_an_uploaded_file(
    db_session: Session,
    make_test_user: MakeTestUser,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _case(db_session, make_test_user, "own_upload") as (caller, file_id, _o):
        tools = _Tools(monkeypatch, caller)
        reference = {"library_file_id": str(file_id)}
        read = {"read": [reference] * 3}
        copy = {"items": [reference] * 3}
        result = ArtifactsRead.model_validate_json(
            tools.run(LibraryReadArguments, read)
        )
        assert result.items[0].text == "     1\tversion 1\n"
        assert result.items[0].file.chat_id is None
        assert tools.error(LibraryPrepareMaterializeArguments, copy) == "the VM started"

        # Find, list and search reach the file as read does.
        find = {"find": [{**reference, "pattern": "version"}]}
        scoped = {**_TITLE_SEARCH, "scope": {"file_refs": [reference]}}
        found_text = ArtifactsFound.model_validate_json(
            tools.run(LibraryFindArguments, find)
        )
        assert [m.text for m in found_text.items[0].matches] == ["version 1"]
        listed = ArtifactList.model_validate_json(tools.run(LibraryListArguments, {}))
        assert file_id in [file.library_file_id for file in listed.files]
        for search in (_TITLE_SEARCH, scoped):
            hits = LibrarySearchResult.model_validate_json(
                tools.run(LibrarySearchArguments, search)
            ).results
            assert file_id in [hit.file.library_file_id for hit in hits]


def test_with_the_library_off_no_tool_or_search_reaches_a_library_file(
    db_session: Session,
    make_test_user: MakeTestUser,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The files stay stored, but chat cannot list, read or find them, and
    search drops them, until the Library is on again."""
    with _case(db_session, make_test_user, "own_upload") as (caller, file_id, _o):
        tools = _Tools(monkeypatch, caller)
        monkeypatch.setattr(app_configs, "LIBRARY_ENABLED", False)
        reference = {"library_file_id": str(file_id)}

        listed = ArtifactList.model_validate_json(tools.run(LibraryListArguments, {}))
        assert file_id not in [file.library_file_id for file in listed.files]
        assert tools.error(LibraryReadArguments, {"read": [reference]}) == (
            _missing_text(_READ, file_id)
        )
        assert library_findable(db_session, caller, [file_id]) == set()

        monkeypatch.setattr(app_configs, "LIBRARY_ENABLED", True)
        assert library_findable(db_session, caller, [file_id]) == {file_id}


def test_with_the_library_off_only_its_own_chat_reaches_a_published_file(
    db_session: Session,
    make_test_user: MakeTestUser,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A file that a chat published and that is in My files is a Library file
    for the other chats of the user."""
    with _case(db_session, make_test_user, "own") as (caller, file_id, _o):
        assert save_chat_file_to_library(db_session, caller, file_id, None)
        own_chat = _calling_chat(db_session, caller, "own", file_id)
        other_chat = _calling_chat(db_session, caller, "own_other_chat", file_id)

        def reached(in_chat: UUID | None) -> bool:
            listed = get_user_published_files_by_id(
                db_session,
                caller.id,
                [file_id],
                chat_session_id=None,
                in_chat=in_chat,
                filters=LibraryListFilters(),
                library_owner=caller,
            )
            found = get_user_published_file(
                db_session,
                caller.id,
                artifact_id=file_id,
                in_chat=in_chat,
                library_owner=caller,
            )
            assert (found is not None) is (file_id in listed)
            return found is not None

        chats = (own_chat, other_chat, None)
        assert [reached(chat) for chat in chats] == [True, True, True]
        monkeypatch.setattr(app_configs, "LIBRARY_ENABLED", False)
        assert [reached(chat) for chat in chats] == [True, False, False]


def test_a_delete_reaches_an_uploaded_file(
    db_session: Session,
    make_test_user: MakeTestUser,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _case(db_session, make_test_user, "own_upload") as (caller, file_id, _o):
        tools = _Tools(monkeypatch, caller)
        delete = ManageLibraryArguments.model_validate(
            {
                "operations": [
                    {"operation": "delete", "target": {"library_file_id": file_id}}
                ]
            }
        )
        card = artifact_operations.delete_approval_details(
            caller.id, delete, in_chat=tools.turn.chat_session_id
        )
        assert card is not None
        assert card.payload == {
            "Delete": [
                f"{effective_file_name(db_session, file_id)} (1 version) from My files"
            ]
        }
        # In a folder, the card gives the path, which tells two files with one
        # name apart.
        plans = create_folder(
            db_session,
            parent=get_or_create_my_files_root(db_session, caller.id),
            name="Plans",
            actor_id=caller.id,
        )
        move_items(db_session, [LibraryItemRef(kind=ItemKind.FILE, id=file_id)], plans)
        db_session.commit()
        card = artifact_operations.delete_approval_details(
            caller.id, delete, in_chat=tools.turn.chat_session_id
        )
        assert card is not None and card.payload is not None
        assert str(card.payload["Delete"]).endswith("from My files / Plans']")
        [result] = ManageResults.model_validate_json(
            tools.run(ManageLibraryArguments, delete.model_dump(mode="json"))
        ).results
        assert result.ok, result.error
        db_session.expire_all()
        assert db_session.get(ChatArtifact, file_id) is None


def _write_errors(tools: _Tools, file_id: UUID, source_file_id: str) -> list[str]:
    """The error of each write tool path on the file, in the order: replace,
    forced replace, library_edit, rename, restore_version, update."""
    target = {"library_file_id": str(file_id)}
    errors = [
        tools.error(model, {**target, "file": "notes.md"})
        for model in (LibraryReplaceLibraryFileArguments, ForcedReplaceArguments)
    ]
    errors.append(
        tools.error(
            LibraryEditArguments,
            {
                "file": str(file_id),
                "version_number": 1,
                "edits": [{"old_text": "version", "new_text": "edition"}],
                "purpose": "Fix a word.",
            },
        )
    )
    tools.turn.start_call.assert_not_called()
    errors.extend(
        tools.error(ManageLibraryArguments, {"operations": [operation]})
        for operation in (
            {"operation": "rename", "target": target, "new_name": "new.md"},
            {"operation": "restore_version", **target, "version_number": 1},
            {"operation": "update", **target, "file_uri": {"file_id": source_file_id}},
        )
    )
    return errors


def _own_chat_file(
    db_session: Session, own: CoeditFile, tools: _Tools
) -> ListedArtifact:
    """A chat file of the chat that the tools call from."""
    chat_id = tools.turn.chat_session_id
    return artifact_operations._published_file(
        db_session,
        own.owner.id,
        ArtifactFileReference(library_file_id=_publish_in_chat(own, chat_id=chat_id)),
        in_chat=chat_id,
    )


def test_each_write_path_refuses_a_file_of_another_user(
    db_session: Session,
    make_test_user: MakeTestUser,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with (
        _case(db_session, make_test_user, "other") as (caller, file_id, _owner),
        coedit_file(db_session, caller) as own,
    ):
        tools = _Tools(monkeypatch, caller)
        source = _own_chat_file(db_session, own, tools)
        missing = f"No file {file_id} that you can change"
        assert _write_errors(tools, file_id, source.file_id) == [missing] * 6
        db_session.expire_all()
        # The file has no new version and its name.
        assert [v.version for v in list_versions(db_session, file_id)] == [1]
        assert effective_file_name(db_session, file_id) == "notes.md"


@pytest.mark.parametrize("by_url", [False, True])
def test_an_update_takes_no_source_of_another_user(
    db_session: Session,
    make_test_user: MakeTestUser,
    monkeypatch: pytest.MonkeyPatch,
    by_url: bool,
) -> None:
    with (
        _case(db_session, make_test_user, "other") as (caller, shared_id, _owner),
        coedit_file(db_session, caller) as own,
    ):
        tools = _Tools(monkeypatch, caller)
        target = _own_chat_file(db_session, own, tools)
        stored = list_versions(db_session, shared_id)[0].file_id
        update_from_shared = {
            "operation": "update",
            "library_file_id": str(target.library_file_id),
            "file_uri": {"file_id": artifact_url(shared_id, 1) if by_url else stored},
        }
        assert tools.error(
            ManageLibraryArguments, {"operations": [update_from_shared]}
        ) == _missing_text(None, shared_id if by_url else stored)
        db_session.expire_all()
        versions = list_versions(db_session, target.library_file_id)
        assert [v.version for v in versions] == [1]


def test_writes_to_the_users_own_chat_file_work(
    db_session: Session, make_test_user: MakeTestUser, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _case(db_session, make_test_user, "own") as (caller, file_id, _owner):
        tools = _Tools(monkeypatch, caller)
        # The restore saves through the submit function, for the file's chat.
        monkeypatch.setattr(
            submit_module, "send_chat_artifact_index_tasks", lambda _ids: None
        )
        tools.turn.chat_session_id = db_session.scalar(
            select(ChatArtifact.chat_session_id).where(ChatArtifact.id == file_id)
        )
        target = {"library_file_id": str(file_id)}
        results = ManageResults.model_validate_json(
            tools.run(
                ManageLibraryArguments,
                {
                    "operations": [
                        {"operation": "rename", "target": target, "new_name": "new.md"},
                        {"operation": "restore_version", **target, "version_number": 1},
                    ]
                },
            )
        )
        assert [result.ok for result in results.results] == [True, True], [
            r.error for r in results.results
        ]
        # Version 1 is the newest: the submit saves no copy of it.
        assert (results.results[1].version_number, results.results[1].note) == (
            1,
            "No new version: version 1 already has this content.",
        )
        # The replace passes the lookup and starts the VM.
        assert (
            tools.error(
                LibraryReplaceLibraryFileArguments, {**target, "file": "new.md"}
            )
            == "the VM started"
        )


def test_a_user_who_is_not_active_gets_one_refusal_from_every_tool(
    db_session: Session,
    make_test_user: MakeTestUser,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _case(db_session, make_test_user, "own_inactive") as (caller, file_id, _o):
        tools = _Tools(monkeypatch, caller)
        target = {"library_file_id": str(file_id)}
        rename = {"operation": "rename", "target": target, "new_name": "new.md"}
        delete = {"operation": "delete", "target": target}
        calls: list[tuple[type[BaseModel], Mapping[str, object]]] = [
            (LibraryListArguments, {}),
            (LibrarySearchArguments, _TITLE_SEARCH),
            (LibraryReadArguments, {"read": [target]}),
            (LibraryFindArguments, {"find": [{**target, "pattern": "own"}]}),
            (LibraryPrepareMaterializeArguments, {"items": [target]}),
            (LibraryReplaceLibraryFileArguments, {**target, "file": "report.md"}),
            (LibraryCreateLibraryFileArguments, {"file": "report.md"}),
            (ManageLibraryArguments, {"operations": [rename]}),
            (ManageLibraryArguments, {"operations": [delete]}),
        ]
        assert [tools.error(*call) for call in calls] == [NO_REACH] * len(calls)
        tools.turn.start_call.assert_not_called()


@pytest.mark.parametrize("relation", ["own_upload", "other"])
def test_list_find_read_and_search_reach_only_the_users_files(
    db_session: Session,
    make_test_user: MakeTestUser,
    monkeypatch: pytest.MonkeyPatch,
    relation: str,
) -> None:
    """The tools reach the user's own upload, which no chat published. They
    say nothing about a file of another user."""
    caller = make_test_user("reach_caller")
    owner = caller if relation == "own_upload" else make_test_user("reach_owner")
    word = f"brief{uuid4().hex[:8]}"
    name = f"{word}.md"
    with coedit_file(
        db_session, owner, name=name, content=b"Intro\n- point one\n"
    ) as file:
        file_id = file.file_id
        tools = _Tools(monkeypatch, caller)
        listed_text = tools.run(LibraryListArguments, {"limit": 50})
        listed = [
            entry
            for entry in ArtifactList.model_validate_json(listed_text).files
            if entry.library_file_id == file_id
        ]
        search_text = tools.run(
            LibrarySearchArguments,
            {"search_query": [{"q": word, "search_title_only": True}]},
        )
        hits = LibrarySearchResult.model_validate_json(search_text).results
        # A library_file_id as file_id, and the url of the Library page.
        references = [
            {"library_file_id": str(file_id)},
            {"file_id": str(file_id)},
            {"file_id": f"{WEB_DOMAIN}/app/library/files/{file_id}"},
        ]
        find = {"find": [{**ref, "pattern": "point"} for ref in references]}
        read = {"read": references}

        if relation == "other":
            missing = f"No file {file_id} that you can read"
            assert listed == []
            assert hits == []
            for text in (listed_text, search_text):
                assert word not in text
            for model, arguments in (
                (LibraryFindArguments, find),
                (LibraryReadArguments, read),
            ):
                message = tools.error(model, arguments)
                assert message.splitlines()[0] == missing
                assert word not in message
                assert owner.email not in message
            return

        assert len(listed) == 1
        assert [hit for hit in hits if hit.file.library_file_id == file_id]
        found = ArtifactsFound.model_validate_json(
            tools.run(LibraryFindArguments, find)
        )
        for item in found.items:
            assert item.file.library_file_id == file_id
            assert [(m.line, m.text) for m in item.matches] == [(2, "- point one")]
        texts = ArtifactsRead.model_validate_json(tools.run(LibraryReadArguments, read))
        assert [item.text for item in texts.items] == [
            "     1\tIntro\n     2\t- point one\n"
        ] * 3
