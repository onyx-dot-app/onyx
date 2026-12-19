"""The Library tools that a turn gets, and their texts."""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import JsonValue, ValidationError

from onyx.llm.model_capabilities import ToolFamily
from onyx.tools.models import ToolCallException
from onyx.tools.tool_implementations.sandbox.models import (
    ForcedReplaceArguments,
    LibraryEditArguments,
    LibraryReplaceLibraryFileArguments,
    ManageLibraryArguments,
    parse_library_url,
)
from onyx.tools.tool_implementations.sandbox.sandbox_tools import (
    SANDBOX_TOOLS,
    ArtifactTool,
    LibraryEditTool,
    LibraryReplaceLibraryFileTool,
    LibraryWriteTool,
    SandboxTool,
)
from onyx.tools.tool_implementations.sandbox.shapes import ArtifactArguments


def _tools(family: ToolFamily) -> list[SandboxTool]:
    toolset = SANDBOX_TOOLS[family]
    turn = SimpleNamespace(
        vm=True,
        shell=toolset.shell,
        user_id=None,
    )
    return [tool(turn) for tool in toolset.turn_tools]  # ty: ignore[invalid-argument-type]


def test_each_family_gets_the_document_tools_last() -> None:
    for toolset in SANDBOX_TOOLS.values():
        assert toolset.turn_tools[-2:] == (LibraryEditTool, LibraryWriteTool)


def test_the_tool_names_in_the_texts_are_filled_in() -> None:
    for family in SANDBOX_TOOLS:
        for tool in _tools(family):
            for field in ("{library_edit}", "{replace}", "{materialize}"):
                assert field not in tool.description, (family, tool.name)


def test_the_artifact_publish_with_a_url_is_a_replace() -> None:
    file_id = uuid4()
    url = f"/app/artifacts/{file_id}"
    forced = ArtifactArguments.model_validate(
        {"url": f"{url}/v2", "file_path": "a.md", "force": True}
    ).request()
    assert isinstance(forced, ForcedReplaceArguments)
    assert forced.expected_current_version is None
    # The base of a plain replace is the copy at file_path, so a url with no
    # version names none.
    for version, expected in (("/v2", 2), ("", None)):
        plain = ArtifactArguments.model_validate(
            {"url": f"{url}{version}", "file_path": "a.md"}
        ).request()
        assert type(plain) is LibraryReplaceLibraryFileArguments
        assert (plain.library_file_id, plain.expected_current_version) == (
            file_id,
            expected,
        )


def test_the_artifact_tool_takes_a_library_page_url() -> None:
    file_id = uuid4()
    turn = SimpleNamespace(vm=True, shell=SANDBOX_TOOLS[ToolFamily.CLAUDE].shell)
    tool = ArtifactTool(turn)  # ty: ignore[invalid-argument-type]
    arguments: dict[str, JsonValue] = {
        "action": "read",
        "url": f"https://onyx.example/app/library/files/{file_id}?version=3",
    }
    request = tool.operation_request(arguments)
    [item] = request.model_dump(mode="json")["read"]
    assert (item["library_file_id"], item["version_number"]) == (str(file_id), 3)


def test_a_library_url_names_its_file_and_version() -> None:
    file_id = uuid4()
    page = f"https://onyx.example/app/library/files/{file_id}"
    assert parse_library_url(page) == (file_id, None)
    assert parse_library_url(f"{page}/?tab=versions&version=4") == (file_id, 4)
    assert parse_library_url(f"/app/artifacts/{file_id}/v2") == (file_id, 2)
    for bad in (
        f"{page}?version=x",
        f"{page}?version=1&version=2",
        "notes.md",
        # Only the Library page path itself names a file.
        f"https://onyx.example/x/app/library/files/{file_id}",
        f"{page}/history",
    ):
        with pytest.raises(ValueError):
            parse_library_url(bad)


def test_an_edit_takes_at_most_one_version() -> None:
    file_id = uuid4()
    edit = {"edits": [{"old_text": "a", "new_text": "b"}], "purpose": "Fix."}
    url = f"/app/artifacts/{file_id}/v2"
    assert LibraryEditArguments.model_validate({**edit, "file": url}).target() == (
        file_id,
        2,
    )
    assert LibraryEditArguments.model_validate(
        {**edit, "file": str(file_id), "version_number": 3}
    ).target() == (file_id, 3)
    # With no version, the tool uses the version that the chat read last.
    assert LibraryEditArguments.model_validate(
        {**edit, "file": str(file_id)}
    ).target() == (file_id, None)
    with pytest.raises(ValidationError, match="the url names version 2"):
        LibraryEditArguments.model_validate({**edit, "file": url, "version_number": 1})
    with pytest.raises(ValidationError):
        LibraryEditArguments.model_validate({**edit, "file": "notes.md"})


def test_a_replace_parses_to_one_type() -> None:
    turn = SimpleNamespace(vm=True, shell=SANDBOX_TOOLS[ToolFamily.OPENAI].shell)
    tool = LibraryReplaceLibraryFileTool(turn)  # ty: ignore[invalid-argument-type]
    # One type for each rule of OPERATION_APPROVAL.
    request = tool.operation_request(
        {"library_file_id": str(uuid4()), "file": "a.md", "expected_current_version": 2}
    )
    assert type(request) is LibraryReplaceLibraryFileArguments


def test_an_edit_with_no_version_shows_no_card() -> None:
    turn = SimpleNamespace(
        vm=True,
        shell=SANDBOX_TOOLS[ToolFamily.OPENAI].shell,
        user_id=uuid4(),
        chat_session_id=uuid4(),
    )
    tool = LibraryEditTool(turn)  # ty: ignore[invalid-argument-type]
    edit: dict[str, JsonValue] = {
        "file": str(uuid4()),
        "edits": [{"old_text": "a", "new_text": "b"}],
        "purpose": "Fix.",
    }
    # Not valid, so the approval check returns before any lookup.
    assert tool.approval_details(edit, run_id="run", call_id="call") is None


def test_an_interrupted_edit_does_not_run_again() -> None:
    turn = SimpleNamespace(vm=True, shell=SANDBOX_TOOLS[ToolFamily.OPENAI].shell)
    tool = LibraryEditTool(turn)  # ty: ignore[invalid-argument-type]
    # Each run of an edit can save a version.
    assert LibraryEditTool.RUNS_AGAIN is False
    assert tool.interrupted_result is not None
    assert tool.interrupted_result.is_error


def test_a_publish_with_path_keeps_its_version_check() -> None:
    turn = SimpleNamespace(vm=True, shell=SANDBOX_TOOLS[ToolFamily.CLAUDE].shell)
    tool = ArtifactTool(turn)  # ty: ignore[invalid-argument-type]
    file_id = uuid4()
    update: dict[str, JsonValue] = {"url": f"/app/artifacts/{file_id}", "path": "f"}
    # A copy of another file replaces the version that the url names: with
    # no version, or with force, the newest version would be overwritten.
    for arguments in (update, {**update, "url": f"{update['url']}/v2", "force": True}):
        with pytest.raises(ToolCallException, match="publish with path takes"):
            tool.operation_request(arguments)
    request = tool.operation_request({**update, "url": f"{update['url']}/v2"})
    assert isinstance(request, ManageLibraryArguments)
    [operation] = request.operations
    assert operation.expected_current_version == 2  # ty: ignore[unresolved-attribute]
