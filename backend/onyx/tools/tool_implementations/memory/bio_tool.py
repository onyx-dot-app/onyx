"""`bio`, the OpenAI family's memory function: the model passes new
information in plain words, and the remember planner turns it into memory
changes that run through the same operations as the other memory functions.
The plan is made once per call, before the approval step, so the approval
card shows the exact entries that it removes, and an approved call runs that
plan."""

from collections.abc import Mapping
from uuid import UUID

from pydantic import JsonValue, ValidationError
from typing_extensions import override

from onyx.agents.tools import ToolInvocation
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.memory import edit_memory, list_memory_files, memory_version
from onyx.llm.cancellation import check_cancelled
from onyx.llm.interfaces import LLM
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.models import ToolResult
from onyx.prompts.memory_dreaming import REMEMBER_HIDDEN_MEMORY
from onyx.prompts.tool_prompts import BIO_DESCRIPTION
from onyx.secondary_llm_flows.memory_dreaming import (
    MAX_MEMORY_CHARS,
    memory_prompt_text,
)
from onyx.secondary_llm_flows.memory_remember import plan_memory_changes
from onyx.secondary_llm_flows.models import RememberPlan
from onyx.tools.interface import parse_tool_arguments
from onyx.tools.models import (
    CodeModeResultKind,
    CodeModeResultSpec,
    MemoryResult,
    ToolApprovalDetails,
    ToolCallException,
    ToolContext,
)
from onyx.tools.tool_implementations.memory.memory_tool import (
    CLAUDE_MEMORY_TOOLS,
    INCOGNITO_MESSAGE,
    NOBODY_TO_APPROVE_MESSAGE,
    MemoryRemovals,
    MemoryTool,
    MemoryToolError,
    Replacement,
    apply_memory_command,
    card_entries,
    check_memory_change,
    entry_changes,
    memory_error_result,
    normalize_memory_path,
)
from onyx.tools.tool_implementations.memory.shapes import (
    BioArguments,
    PlannedBioArguments,
)
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import get_current_incognito_record_mode

logger = setup_logger()


class BioTool(MemoryTool):
    NAME = "bio"
    STEP_COMMAND = "remember"
    DESCRIPTION = BIO_DESCRIPTION
    ARGUMENTS = BioArguments
    STRICT = True
    REMOVES = True

    def __init__(
        self,
        tool_id: int,
        user_id: UUID,
        chat_session_id: UUID | None,
        removals: MemoryRemovals,
        can_read: bool,
        llm: LLM,
    ) -> None:
        super().__init__(tool_id, user_id, chat_session_id, removals, can_read, llm)
        self.complete_arguments = self._with_plan

    @property
    def code_mode_result(self) -> CodeModeResultSpec:
        return CodeModeResultSpec(
            kind=CodeModeResultKind.TEXT,
            annotation="str",
            returns="A short note that names the memory files that changed.",
        )

    def _with_plan(self, arguments: dict[str, JsonValue]) -> dict[str, JsonValue]:
        """The arguments with the plan. Incognito is refused here, before the
        plan's model call; every call runs with a plan, so no change runs
        in incognito."""
        args = parse_tool_arguments(BioArguments, arguments)
        if get_current_incognito_record_mode() is not None:
            raise ToolCallException(INCOGNITO_MESSAGE, f"Error: {INCOGNITO_MESSAGE}")
        with get_session_with_current_tenant() as db_session:
            files = list_memory_files(self._user_id, db_session)
            texts = {file.path: file.memory_text for file in files}
            memory = (
                memory_prompt_text(files, {}, MAX_MEMORY_CHARS)
                if self._can_read
                else REMEMBER_HIDDEN_MEMORY
            )
        try:
            commands = plan_memory_changes(args.new_information, memory, self._llm)
        except Exception as error:
            logger.exception("The remember planner failed")
            raise ToolCallException(
                f"The remember planner failed: {error}",
                "Error: the memory change could not be planned, so nothing was "
                "saved. Try again.",
            ) from error
        if not self._can_read:
            commands = [c for c in commands if c.command in ("append", "create")]
        # The plan as it would run on the files the planner read, for the
        # entries it removes. It runs only on these versions, so a change
        # that fails here fails when it runs.
        after = dict(texts)
        scratch: list[Replacement] = []
        versions: dict[str, str | None] = {}
        for command in commands:
            try:
                path = normalize_memory_path(command.path)
            except MemoryToolError:
                continue
            versions[path] = memory_version(texts[path]) if path in texts else None
            try:
                apply_memory_command(command.request(), after, scratch)
            except MemoryToolError:
                continue
        removes: list[str] = []
        replaces_with: list[str] = []
        for path in versions:
            removed, added = entry_changes(texts.get(path), after.get(path))
            if len(added) < len(removed):
                removes += removed
                replaces_with += added
        plan = RememberPlan(
            commands=commands,
            versions=versions,
            removes=removes,
            replaces_with=replaces_with,
        )
        return {**arguments, "plan": plan.model_dump(mode="json")}

    @override
    def approval_details(
        self, arguments: dict[str, JsonValue]
    ) -> ToolApprovalDetails | None:
        try:
            planned = PlannedBioArguments.model_validate(arguments)
        except ValidationError:
            return None
        plan = planned.plan
        if not plan.removes:
            return None
        payload: dict[str, JsonValue] = {
            "remember": planned.new_information,
            "remove": card_entries(plan.removes),
        }
        if plan.replaces_with:
            payload["replace with"] = card_entries(plan.replaces_with)
        return ToolApprovalDetails(display_name="Remove from memory", payload=payload)

    @override
    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        plan = parse_tool_arguments(PlannedBioArguments, invocation.arguments).plan
        if not plan.commands and not self._can_read:
            return ToolResult(
                content="Error: nothing was saved. The user turned off reading "
                "memories, so bio can only add new entries.",
                is_error=True,
            )
        if not plan.commands:
            return ToolResult(
                content="Memory already holds this, so nothing changed.",
                details=MemoryResult(command="remember", path=None),
            )
        if self._removals == "refuse" and plan.removes:
            return ToolResult(
                content=f"Error: {NOBODY_TO_APPROVE_MESSAGE}", is_error=True
            )
        saved: list[str] = []
        skipped: list[str] = []
        try:
            with edit_memory(self._user_id, self._chat_session_id) as edit:
                for path, version in plan.versions.items():
                    current = edit.files.get(path)
                    if (
                        None if current is None else memory_version(current)
                    ) != version:
                        raise MemoryToolError(
                            "Memory changed after this change was planned, so "
                            "nothing was saved. Call bio again."
                        )
                for command in plan.commands:
                    request = command.request()
                    try:
                        path = normalize_memory_path(request.path)
                        check_memory_change(
                            request, path, edit.files.get(path), self._can_read
                        )
                        apply_memory_command(request, edit.files, edit.replacements)
                    except MemoryToolError as error:
                        skipped.append(str(error))
                        continue
                    if path not in saved:
                        saved.append(path)
                check_cancelled()
        except MemoryToolError as error:
            return memory_error_result(error)
        if not saved:
            return ToolResult(
                content="Error: nothing was saved. " + " ".join(skipped),
                is_error=True,
            )
        text = f"Saved to {', '.join(saved)}."
        if skipped:
            text += " Some changes were not saved: " + " ".join(skipped)
        return ToolResult(
            content=text,
            details=MemoryResult(command="remember", path=saved[0]),
        )


# The memory functions of each tool family.
MEMORY_TOOLS: Mapping[ToolFamily, tuple[type[MemoryTool], ...]] = {
    ToolFamily.CLAUDE: CLAUDE_MEMORY_TOOLS,
    ToolFamily.OPENAI: (BioTool,),
}
