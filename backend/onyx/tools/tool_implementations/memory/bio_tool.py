"""`bio`, the OpenAI family's memory function: the model passes new
information in plain words, and the remember planner turns it into memory
changes that run through the same operations as the other memory functions."""

from collections.abc import Mapping

from typing_extensions import override

from onyx.agents.tools import ToolInvocation
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.memory import edit_memory, list_memory_files, memory_version
from onyx.llm.cancellation import check_cancelled
from onyx.llm.constants import APPROX_CHARS_PER_TOKEN
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.models import ToolResult
from onyx.prompts.memory_dreaming import (
    REMEMBER_HIDDEN_MEMORY,
    REMEMBER_SYSTEM_PROMPT,
    REMEMBER_USER_PROMPT,
)
from onyx.prompts.tool_prompts import BIO_DESCRIPTION
from onyx.secondary_llm_flows.memory_dreaming import (
    MAX_MEMORY_CHARS,
    memory_prompt_text,
    room_tokens,
)
from onyx.secondary_llm_flows.memory_remember import plan_memory_changes
from onyx.tools.interface import parse_tool_arguments
from onyx.tools.models import (
    CodeModeResultKind,
    CodeModeResultSpec,
    MemoryResult,
    ToolContext,
)
from onyx.tools.tool_implementations.memory.memory_tool import (
    CLAUDE_MEMORY_TOOLS,
    INCOGNITO_MESSAGE,
    MemoryTool,
    MemoryToolError,
    apply_memory_command,
    check_memory_change,
    normalize_memory_path,
)
from onyx.tools.tool_implementations.memory.shapes import BioArguments
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import get_current_incognito_record_mode

logger = setup_logger()


class BioTool(MemoryTool):
    NAME = "bio"
    STEP_COMMAND = "remember"
    DESCRIPTION = BIO_DESCRIPTION
    ARGUMENTS = BioArguments
    STRICT = True

    @property
    def code_mode_result(self) -> CodeModeResultSpec:
        return CodeModeResultSpec(
            kind=CodeModeResultKind.TEXT,
            annotation="str",
            returns="A short note that names the memory files that changed.",
        )

    @override
    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        args = parse_tool_arguments(BioArguments, invocation.arguments)
        # Before the plan's model call: no change runs in incognito.
        if get_current_incognito_record_mode() is not None:
            return ToolResult(content=f"Error: {INCOGNITO_MESSAGE}", is_error=True)
        with get_session_with_current_tenant() as db_session:
            files = list_memory_files(self._user_id, db_session)
            versions_read = {
                file.path: memory_version(file.memory_text) for file in files
            }
            memory, unread = (
                memory_prompt_text(
                    files,
                    {},
                    min(
                        MAX_MEMORY_CHARS,
                        room_tokens(
                            self._llm,
                            REMEMBER_SYSTEM_PROMPT,
                            REMEMBER_USER_PROMPT,
                            args.new_information,
                        )
                        * APPROX_CHARS_PER_TOKEN,
                    ),
                )
                if self._can_read
                else (REMEMBER_HIDDEN_MEMORY, [])
            )
        # The plan's model call runs outside the memory write lock; the plan
        # runs only while each file it names is as the planner read it.
        try:
            planned = plan_memory_changes(args.new_information, memory, self._llm)
        except Exception:
            logger.exception("The remember planner failed")
            return ToolResult(
                content="Error: the memory change could not be planned, so "
                "nothing was saved. Try again.",
                is_error=True,
            )
        # The planner saw no text of an unread file, so it may only add to it;
        # with reading off it may only add.
        commands = [
            c
            for c in planned
            if c.command in ("append", "create")
            or (
                self._can_read
                and (c.path or "").strip().removeprefix("/") not in unread
            )
        ]
        not_read = sorted({c.path or "" for c in planned if c not in commands} - {""})
        unread_note = (
            f" {', '.join(not_read)} could not be changed, only added to: "
            + (
                "the user turned off reading memories."
                if not self._can_read
                else "memory is too large for bio to read them."
            )
            if not_read
            else ""
        )
        # A plan that changes an unread file can depend on that change, such
        # as a move into it, so none of it runs. With reading off the plan
        # keeps only additions, which depend on nothing.
        if not commands or (not_read and self._can_read):
            return (
                ToolResult(
                    content="Error: nothing was saved." + unread_note,
                    is_error=True,
                )
                if not_read or not self._can_read
                else ToolResult(
                    content="Memory already holds this, so nothing changed.",
                    details=MemoryResult(command="remember", path=None),
                )
            )
        saved: list[str] = []
        try:
            # All or nothing: a plan that moves an entry must not keep only
            # its removal.
            with edit_memory(self._user_id, self._chat_session_id) as edit:
                for command in commands:
                    path = normalize_memory_path(command.path)
                    current = edit.files.get(path)
                    if (
                        None if current is None else memory_version(current)
                    ) != versions_read.get(path):
                        raise MemoryToolError(
                            "Memory changed after this change was planned, so "
                            "nothing was saved. Call bio again."
                        )
                for command in commands:
                    request = command.request()
                    path = normalize_memory_path(request.path)
                    check_memory_change(
                        request, path, edit.files.get(path), self._can_read
                    )
                    apply_memory_command(request, edit.files, edit.replacements)
                    if path not in saved:
                        saved.append(path)
                check_cancelled()
        except MemoryToolError as error:
            return ToolResult(
                content=f"Error: nothing was saved. {error}{unread_note}",
                is_error=True,
            )
        return ToolResult(
            content=f"Saved to {', '.join(saved)}.{unread_note}",
            details=MemoryResult(command="remember", path=saved[0]),
        )


# The memory functions of each tool family.
MEMORY_TOOLS: Mapping[ToolFamily, tuple[type[MemoryTool], ...]] = {
    ToolFamily.CLAUDE: CLAUDE_MEMORY_TOOLS,
    ToolFamily.OPENAI: (BioTool,),
}
