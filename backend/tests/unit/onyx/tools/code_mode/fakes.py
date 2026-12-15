"""Fake tools for code mode tests."""

import json
import threading
import time
from collections.abc import Callable
from datetime import datetime
from io import BytesIO
from uuid import UUID

import pytest
from mcp.types import ElicitResult
from PIL import Image
from pydantic import JsonValue

from onyx.agents.tools import ToolExecutionMode, ToolInvocation, ToolOutcome
from onyx.configs.constants import DocumentSource
from onyx.context.search.models import SearchDoc, SearchDocsResponse
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.models import ToolDefinition, ToolResult
from onyx.server.features.sandbox.harness_base import (
    SandboxFileNotFoundError,
    SandboxFileTooLargeError,
)
from onyx.tools.interface import Tool
from onyx.tools.models import (
    CodeModeExposure,
    CodeModeFunctionName,
    CustomToolCallSummary,
    IntegrationActionRef,
    ToolContext,
)
from onyx.tools.ordering import ToolRank
from onyx.tools.tool_implementations.code_mode import cells as cells_module
from onyx.tools.tool_implementations.code_mode.models import (
    SandboxLimits,
)
from onyx.tools.tool_implementations.images.image_generation_tool import (
    ImageGenerationTool,
)
from onyx.tools.tool_implementations.mcp import file_references
from onyx.tools.tool_implementations.mcp.file_references import (
    FileReferenceError,
    ImageFile,
)
from onyx.tools.tool_implementations.mcp.mcp_tool import MCPTool
from onyx.tools.tool_implementations.question.models import SavedElicitation
from onyx.tools.tool_implementations.web_search.web_search_tool import WebSearchTool
from onyx.tools.tool_name import model_tool_name

RunFunction = Callable[[ToolInvocation, ToolContext], ToolOutcome]


class FakeTool(Tool):
    rank = ToolRank.INTEGRATION

    def __init__(
        self,
        name: str,
        run: RunFunction,
        *,
        parameters: dict[str, JsonValue] | None = None,
        description: str = "A fake tool.",
        execution_mode: ToolExecutionMode = ToolExecutionMode.PARALLEL,
        exposure: CodeModeExposure = CodeModeExposure.IMMEDIATE,
        namespace: str | None = None,
        namespace_description: str | None = None,
    ) -> None:
        self._name = name
        self._namespace = namespace
        self._namespace_description = namespace_description
        self._exposure = exposure
        self._run_function = run
        self._parameters: dict[str, JsonValue] = (
            parameters
            if parameters is not None
            else {
                "type": "object",
                "properties": {"value": {"type": "string", "description": "A value."}},
                "required": ["value"],
            }
        )
        self._description = description
        self._execution_mode = execution_mode

    @property
    def id(self) -> int:
        return 7

    @property
    def name(self) -> str:
        return self._name

    @property
    def description(self) -> str:
        return self._description

    @property
    def display_name(self) -> str:
        return self._name

    @property
    def execution_mode(self) -> ToolExecutionMode:
        return self._execution_mode

    @property
    def code_mode_exposure(self) -> CodeModeExposure:
        return self._exposure

    @property
    def code_mode_function_name(self) -> CodeModeFunctionName:
        return CodeModeFunctionName(
            name=self._name,
            namespace=self._namespace,
            namespace_description=self._namespace_description,
        )

    def tool_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name=self._name,
            description=self._description,
            parameters=self._parameters,
        )

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolOutcome:
        return self._run_function(invocation, context)


# Sandbox limits for tests that run real programs.
LIMITS = SandboxLimits(
    lifetime_seconds=10,
    max_tool_calls=20,
    max_output_chars=2_000,
    max_memory_bytes=32 * 1024 * 1024,
    max_cpu_seconds=2,
)


def search_doc(document_id: str) -> SearchDoc:
    return SearchDoc(
        document_id=document_id,
        chunk_ind=0,
        semantic_identifier=f"Title {document_id}",
        link=f"https://example.com/{document_id}",
        blurb="blurb",
        source_type=DocumentSource.WEB,
        boost=1,
        hidden=False,
        metadata={},
        match_highlights=[],
        updated_at=datetime(2026, 1, 1),
    )


def search_result(document_ids: list[str], citation_start: int) -> ToolResult:
    """A result shaped like the built-in search tools' output."""
    mapping = {
        citation_start + offset: document_id
        for offset, document_id in enumerate(document_ids)
    }
    content = json.dumps(
        {
            "results": [
                {
                    "document": number,
                    "title": f"Title {document_id}",
                    "content": f"Content of {document_id}",
                }
                for number, document_id in mapping.items()
            ]
        }
    )
    return ToolResult(
        content=content,
        details=SearchDocsResponse(
            search_docs=[search_doc(document_id) for document_id in document_ids],
            citation_mapping=mapping,
        ),
    )


class FakeWebSearchTool(WebSearchTool):
    """A web search tool with a scripted run; stubs treat it as a search tool."""

    def __init__(self, run: RunFunction, *, supports_site_filter: bool = True) -> None:
        self._id = 3
        self._run_function = run
        self._supports_site_filter = supports_site_filter

    @property
    def supports_site_filter(self) -> bool:
        return self._supports_site_filter

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:
        outcome = self._run_function(invocation, context)
        assert isinstance(outcome, ToolResult)
        return outcome


class FakeImageGenerationTool(ImageGenerationTool):
    """An image generation tool without a provider; only its stub is used."""

    def __init__(self) -> None:
        self._id = 5


class FakeMCPTool(MCPTool):
    """An MCP tool whose server is scripted; results use the MCP envelope."""

    def __init__(
        self,
        name: str,
        run: RunFunction,
        parameters: dict[str, JsonValue],
        *,
        server: str = "acme",
        server_description: str | None = None,
        output_schema: dict[str, JsonValue] | None = None,
        integration_id: int = 1,
        action_id: int = 1,
    ) -> None:
        """``action_id``: the integration action, which an approval of a call
        names."""
        self.integration_action = IntegrationActionRef(
            integration_id=integration_id, action_id=action_id, key=name
        )
        self._integration_id = integration_id
        self._integration_name = server
        self._namespace_description = server_description
        self._mcp_tool_name = name
        self._server_name = server
        self.model_name_source = (server, name, f"action:{action_id}")
        self._output_schema = output_schema
        self._name = model_tool_name(server, name)
        self._description = f"MCP tool {name}."
        self._display_name = name
        self._tool_definition = parameters
        self._run_function = run

    def _run(
        self,
        invocation: ToolInvocation,
        context: ToolContext,
        form: SavedElicitation | None = None,  # noqa: ARG002
        reply: ElicitResult | None = None,  # noqa: ARG002
    ) -> ToolResult:
        """A `{"tool_result": value}` result gets the CallToolResult that
        MCPTool attaches: the value as text, and as structured content when
        it is an object."""
        outcome = self._run_function(invocation, context)
        assert isinstance(outcome, ToolResult)
        if outcome.is_error or outcome.details is not None:
            return outcome
        value = json.loads(outcome.content)["tool_result"]
        call_result: dict[str, JsonValue] = {
            "content": [{"type": "text", "text": json.dumps(value)}],
            "isError": False,
        }
        if isinstance(value, dict):
            call_result["structuredContent"] = value
        return outcome.model_copy(
            update={
                "details": CustomToolCallSummary(
                    tool_name=self._name,
                    response_type="json",
                    tool_result={"tool_result": value},
                    call_result=call_result,
                )
            }
        )


def echo(invocation: ToolInvocation, _context: ToolContext) -> ToolOutcome:
    """A tool that returns its `value` argument as `{"echo": value}`."""
    return ToolResult(content=json.dumps({"echo": invocation.arguments["value"]}))


def search(invocation: ToolInvocation, context: ToolContext) -> ToolOutcome:
    """A search tool that finds two documents for each query."""
    queries = invocation.arguments["queries"]
    assert isinstance(queries, list)
    return search_result(
        [f"{query}-{n}" for query in queries for n in range(2)],
        context.next_citation_num,
    )


def until(condition: Callable[[], bool], timeout: float = 10.0) -> None:
    """Wait for `condition`; fails the test after `timeout` seconds."""
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "the condition did not hold in time"
        time.sleep(0.01)


CHAT_SESSION_ID = UUID(int=1)


def _png() -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (4, 4), "red").save(buffer, format="PNG")
    return buffer.getvalue()


# Files in the chat's VM, by path; the large one is over any test limit.
VM_FILES = {
    "out/chart.png": _png(),
    "out/notes.txt": b"not an image",
    "out/large.png": _png() + b"\0" * 1024,
}


def read_vm_file(path: str, max_bytes: int) -> bytes:
    """Reads VM_FILES as a sandbox reads its VM."""
    if path not in VM_FILES:
        raise SandboxFileNotFoundError(path)
    if len(VM_FILES[path]) > max_bytes:
        raise SandboxFileTooLargeError(f"{path!r} is over {max_bytes} bytes")
    return VM_FILES[path]


def fake_image_files(
    monkeypatch: pytest.MonkeyPatch,
    gate: threading.Event | None = None,
    saved_from_vm: bool = False,
) -> list[str]:
    """Give image() the chat's images without a database: each reference that
    starts with "img-" is one, any other is no image. Returns the references
    that image() looked up, in order; with `gate`, each lookup waits for it.
    With `saved_from_vm`, each image is a file saved from the VM."""
    looked_up: list[str] = []

    def image_file(
        reference: str,
        _max_bytes: int,
        *,
        chat_session_id: UUID,
        sandbox_read_file: Callable[[str, int], bytes] | None,  # noqa: ARG001
        cancellation: CancellationSignal,  # noqa: ARG001
    ) -> ImageFile:
        assert chat_session_id == CHAT_SESSION_ID
        looked_up.append(reference)
        if gate is not None:
            assert gate.wait(10)
        if not reference.startswith("img-"):
            raise FileReferenceError(f"{reference!r} is not an image.")
        # A reference after a `#` names the same file another way.
        return ImageFile(
            file_id=f"{reference.partition('#')[0]}-file", saved_from_vm=saved_from_vm
        )

    monkeypatch.setattr(cells_module, "image_file", image_file)
    return looked_up


def fake_saves(monkeypatch: pytest.MonkeyPatch) -> list[tuple[bytes, str, str]]:
    """Save chat files without a file store; returns the (content, name,
    MIME type) of each saved file."""
    saved: list[tuple[bytes, str, str]] = []

    def save(
        content: bytes, *, display_name: str, file_type: str, chat_session_id: UUID
    ) -> str:
        assert chat_session_id == CHAT_SESSION_ID
        saved.append((content, display_name, file_type))
        return f"saved-{len(saved)}"

    monkeypatch.setattr(file_references, "save_chat_output_file", save)
    return saved
