"""Every Library tool operation has an approval rule
(artifact_operations.OPERATION_APPROVAL), and one without a rule asks."""

from types import SimpleNamespace
from typing import get_args
from uuid import uuid4

import pytest
from pydantic import BaseModel, JsonValue, ValidationError

from onyx.integrations.models import LIBRARY_UNRULED_WRITE_ACTION
from onyx.llm.model_capabilities import ToolFamily
from onyx.tools.models import ToolApprovalDetails
from onyx.tools.tool_implementations.sandbox import artifact_operations
from onyx.tools.tool_implementations.sandbox.artifact_operations import (
    OPERATION_APPROVAL,
    WriteApproval,
    approval_cards,
    operation_approval,
)
from onyx.tools.tool_implementations.sandbox.models import (
    ArtifactFileReference,
    FileUri,
    ForcedReplaceArguments,
    LibraryRequest,
    ManageLibraryArguments,
    ManageOperation,
    artifact_url,
)
from onyx.tools.tool_implementations.sandbox.sandbox_tools import (
    ArtifactTool,
    _LibraryTool,
)
from onyx.tools.tool_implementations.sandbox.shapes import (
    SHELL_SHAPES,
    ArtifactAction,
    ArtifactArguments,
)

_REQUESTS: tuple[type[BaseModel], ...] = get_args(LibraryRequest)
_MANAGE_OPERATIONS: tuple[type[BaseModel], ...] = get_args(get_args(ManageOperation)[0])

_URL = artifact_url(uuid4(), 1)
# A call of each action of the artifact tool, and of each form of publish.
_ARTIFACT_CALLS: dict[str, list[dict[str, JsonValue]]] = {
    "publish": [
        {"file_path": "a.md"},
        {"url": _URL, "file_path": "a.md"},
        {"url": _URL, "file_path": "a.md", "force": True},
        {"url": _URL, "path": "file-id"},
    ],
    "list": [{}, {"query": "plan"}],
    "read": [
        {"url": _URL},
        {"url": _URL, "out_dir": "in"},
        {"url": _URL, "query": "a"},
    ],
    "delete": [{"url": _URL}],
    "rename": [{"url": _URL, "name": "b.md"}],
    "restore": [{"url": _URL}],
    "save_to_library": [{"url": _URL}, {"url": _URL, "folder_id": str(uuid4())}],
}


def _rules(request: BaseModel) -> list[WriteApproval]:
    operations = (
        request.operations if isinstance(request, ManageLibraryArguments) else [request]
    )
    assert all(type(operation) in OPERATION_APPROVAL for operation in operations)
    return [operation_approval(operation) for operation in operations]


def test_every_operation_has_an_approval_rule() -> None:
    assert ManageLibraryArguments in _REQUESTS
    operations = {*_REQUESTS, *_MANAGE_OPERATIONS} - {ManageLibraryArguments}
    assert set(OPERATION_APPROVAL) == operations


def test_every_artifact_action_has_an_approval_rule() -> None:
    assert set(_ARTIFACT_CALLS) == set(get_args(ArtifactAction))
    calls = {**_ARTIFACT_CALLS}
    # A url with no version is a publish too.
    calls["publish"] = [
        *calls["publish"],
        {"url": _URL.rsplit("/v", 1)[0], "file_path": "a.md"},
    ]
    for action, action_calls in calls.items():
        for call in action_calls:
            request = ArtifactArguments.model_validate(
                {"action": action, **call}
            ).request()
            assert _rules(request), (action, call)


def _library_tools(base: type[_LibraryTool]) -> list[type[_LibraryTool]]:
    """The concrete subclasses of `base`; a private class is a shared base."""
    return [
        tool
        for subclass in base.__subclasses__()
        for tool in (subclass, *_library_tools(subclass))
        if not tool.__name__.startswith("_")
    ]


def test_every_tool_that_writes_is_a_gated_tool() -> None:
    """A tool with no `approval` never asks, whatever its card is."""
    tools = _library_tools(_LibraryTool)
    assert ArtifactTool in tools
    for tool in tools:
        turn = SimpleNamespace(vm=True, shell=SHELL_SHAPES[ToolFamily.OPENAI])
        shown = tool(turn).arguments  # ty: ignore[invalid-argument-type]
        arguments = next(
            model
            for model in shown.__mro__
            if issubclass(model, BaseModel)
            and (
                model in OPERATION_APPROVAL
                or model in (ArtifactArguments, ManageLibraryArguments)
            )
        )
        if arguments is ArtifactArguments:
            writes = True
        elif arguments is ManageLibraryArguments:
            writes = any(
                OPERATION_APPROVAL[operation] is not WriteApproval.NONE
                for operation in _MANAGE_OPERATIONS
            )
        else:
            # KeyError: a new tool whose arguments have no rule.
            writes = OPERATION_APPROVAL[arguments] is not WriteApproval.NONE
        assert (tool.approval is not None) is writes, tool.NAME


# No chat grant approves the card of an operation with no rule.
_ASK = ToolApprovalDetails(
    display_name="Change Library files", builtin_action=LIBRARY_UNRULED_WRITE_ACTION
)


def test_only_a_delete_and_a_forced_save_ask() -> None:
    asks = {
        operation: rule
        for operation, rule in OPERATION_APPROVAL.items()
        if rule is not WriteApproval.NONE
    }
    assert {type_.__name__ for type_ in asks} == {
        "DeleteOperation",
        ForcedReplaceArguments.__name__,
    }
    assert asks[ForcedReplaceArguments] is WriteApproval.FORCED


@pytest.mark.parametrize("text", ["a\x00b", "a\nb", "\x7f", "a\x1fb"])
def test_a_file_reference_takes_no_control_character(text: str) -> None:
    for model, arguments in (
        (ArtifactFileReference, {"file_id": text}),
        (FileUri, {"file_id": text}),
        (ArtifactArguments, {"action": "read", "path": text}),
        (ArtifactArguments, {"action": "read", "paths": [text]}),
    ):
        with pytest.raises(ValidationError, match="control characters"):
            model.model_validate(arguments)
    assert ArtifactFileReference(file_id="a b-c_d.e").file_id == "a b-c_d.e"


class _NewWrite(BaseModel):
    library_file_id: str = "id"


def test_an_operation_without_a_rule_asks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        artifact_operations, "_require_active_user", lambda _user_id: None
    )
    assert operation_approval(_NewWrite()) is WriteApproval.ALWAYS
    assert approval_cards(
        uuid4(),
        _NewWrite(),  # ty: ignore[invalid-argument-type]
        in_chat=uuid4(),
    ) == (None, _ASK)


def test_a_read_looks_up_no_user(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_lookup(_user_id: object) -> None:
        raise AssertionError("a read needs no approval")

    monkeypatch.setattr(artifact_operations, "_require_active_user", no_lookup)
    request = ArtifactArguments.model_validate({"action": "list"}).request()
    assert approval_cards(uuid4(), request, in_chat=uuid4()) == (None, None)
