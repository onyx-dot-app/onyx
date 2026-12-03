"""Run with uvicorn scripts.prompt_visualizer.app:app --app-dir backend."""

import hashlib
import inspect
import json
from collections.abc import Mapping
from difflib import unified_diff
from pathlib import Path
from trace import Trace
from typing import Literal, NamedTuple
from urllib.parse import urlencode

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse
from jinja2 import Environment, FileSystemLoader, StrictUndefined
from pydantic import BaseModel, JsonValue
from scripts.prompt_visualizer.preview import (
    COMPANY_NAME,
    MCP_LOOKUP,
    STAGES,
    preview,
)
from scripts.prompt_visualizer.research import (
    RESEARCH_SOURCES,
    RESEARCH_STAGES,
    research_preview,
)

from onyx.agents.compaction import (
    compact_history,
    context_budget,
    messages_after_compaction,
)
from onyx.agents.tools import AgentTool
from onyx.chat.citation_utils import remap_received_citations
from onyx.chat.files import build_file_context, extract_context_files
from onyx.chat.models import accepted_input_messages
from onyx.chat.prompt_formatting import prepare_model_messages
from onyx.chat.prompt_utils import (
    _create_file_tool_metadata_message,
    _deduplicate_search_passages,
    build_chat_prompt,
    build_chat_reminder,
    build_reminder_message,
    build_system_prompt,
    build_user_information_prompt,
    combine_chat_instructions,
    prepare_prompt,
)
from onyx.chat.run_store import agent_result_message
from onyx.llm.model_request import AssistantMessage as RequestAssistantMessage
from onyx.llm.model_request import (
    CacheableMessage,
    merge_leading_system_messages,
    serialize_request,
    serialize_tools,
)
from onyx.llm.multi_llm import prepare_request_messages
from onyx.llm.prompt_cache.providers.openai import CACHE_BREAKPOINT_FLAG
from onyx.prompts.chat_prompts import COMPANY_NAME_BLOCK
from onyx.prompts.prompt_utils import apply_prompt_placeholders
from onyx.skills.chat import render_skills_catalog
from onyx.tools.models import CodeModeExposure
from onyx.tools.ordering import tool_order
from onyx.tools.tool_implementations.code_mode.code_mode_tool import CodeModeTool

BACKEND = Path(__file__).resolve().parents[2]
app = FastAPI(docs_url=None, redoc_url=None)
TEMPLATES = Environment(
    loader=FileSystemLoader(Path(__file__).parent),
    autoescape=True,
    undefined=StrictUndefined,
)


def readable_tool_result(text: str) -> str:
    if not text.lstrip().startswith(("{", "[")):
        return text
    try:
        value = json.loads(text)
    except ValueError:
        return text
    return json.dumps(value, ensure_ascii=False, indent=2)


TEMPLATES.filters["readable_tool_result"] = readable_tool_result


# Binary prompt modifiers share the same inputs as graph branches.
ENABLED_VALUES = {
    "Firecracker VMs": "On",
    "Project instructions": "On",
    "Date awareness": "On",
    "Company context": "On",
    "Reminders": "Enabled",
    "Task prompt": "Custom task",
    "Request context": "Additional context",
    "Earlier citations": "Available",
    "Vision": "Enabled",
}


class SamplePath(NamedTuple):
    name: str
    stage: int
    settings: dict[str, str]
    final_tools: bool = False


class SampleFlow(NamedTuple):
    name: str
    paths: tuple[SamplePath, ...]


FULL_WORKSPACE = {"Tools": "All tools", "Skills": "Catalog"}
WEB_RESEARCH = {"Previous step": "Web search"}
MCP_WORKSPACE = FULL_WORKSPACE | {"MCP server": "Release desk"}

SAMPLE_FLOWS = (
    SampleFlow(
        "Chat setup",
        (
            SamplePath("Default chat", 0, {}),
            SamplePath(
                "Empty workspace",
                0,
                {
                    "Tools": "New workspace",
                    "Personalization": "Language default",
                    "Firecracker VMs": "Off",
                },
            ),
            SamplePath(
                "All tools with delegation",
                0,
                FULL_WORKSPACE,
            ),
            SamplePath(
                "Personalized project",
                1,
                {
                    "Agent": "Custom",
                    "Project instructions": "On",
                    "Project files": "Inline document",
                    "Personalization": "Profile and memories · French",
                },
            ),
            SamplePath(
                "Compacted attachment",
                3,
                {"History": "Compacted attachment", "Tools": "File reader"},
            ),
        ),
    ),
    SampleFlow(
        "Web research",
        (
            SamplePath("After web search", 3, WEB_RESEARCH),
            SamplePath(
                "Generate an image",
                3,
                WEB_RESEARCH | {"Previous step": "Web search → generated image"},
            ),
            SamplePath(
                "Receive a child result",
                3,
                WEB_RESEARCH
                | {
                    "Between-step input": "Child result with citation",
                },
            ),
            SamplePath(
                "Answer on the last cycle", 3, WEB_RESEARCH | {"Cycle": "Last allowed"}
            ),
        ),
    ),
    SampleFlow(
        "MCP release lookup",
        (
            SamplePath(
                "Before lookup",
                3,
                MCP_WORKSPACE,
                final_tools=True,
            ),
            SamplePath(
                "After lookup",
                3,
                MCP_WORKSPACE | {"Previous step": "MCP release lookup"},
                final_tools=True,
            ),
        ),
    ),
)
RESEARCH_FLOWS = (
    SampleFlow(
        "Research a question",
        (
            SamplePath("Start with a question", 0, {}),
            SamplePath(
                "Plan after a clarification",
                1,
                {"Planning route": "After user clarification"},
            ),
            SamplePath(
                "Inspect a web search result",
                3,
                {"Research sources": "Web only", "Worker step": "After search"},
            ),
            SamplePath("Report at the time limit", 4, {"Report trigger": "Time limit"}),
        ),
    ),
)
SOURCES = (
    (
        combine_chat_instructions,
        build_chat_prompt,
        build_system_prompt,
        apply_prompt_placeholders,
    ),
    (
        build_user_information_prompt,
        render_skills_catalog,
        extract_context_files,
        prepare_prompt,
    ),
    (
        build_file_context,
        context_budget,
        compact_history,
        messages_after_compaction,
        prepare_prompt,
    ),
    (
        build_chat_reminder,
        build_reminder_message,
        _create_file_tool_metadata_message,
        _deduplicate_search_passages,
        accepted_input_messages,
        agent_result_message,
        remap_received_citations,
    ),
    (
        prepare_model_messages,
        prepare_request_messages,
        serialize_request,
        merge_leading_system_messages,
    ),
)


def message_payloads(messages: list[BaseModel]) -> list[dict[str, JsonValue]]:
    rendered = [m.model_dump(mode="json", exclude_none=True) for m in messages]
    for message, data in zip(messages, rendered, strict=True):
        if isinstance(message, CacheableMessage) and message.cache_breakpoint:
            data[CACHE_BREAKPOINT_FLAG] = True
    return rendered


def message_lines(messages: list[dict[str, JsonValue]]) -> list[str]:
    lines = []
    for message in messages:
        lines.append(f"[{message['role']}]")
        for key, value in message.items():
            if key == "content" and isinstance(value, str):
                lines.extend(value.splitlines())
            elif key != "role":
                lines.append(f"{key} = {json.dumps(value, ensure_ascii=False)}")
    return lines


def selected_choices(
    query: Mapping[str, str], options: Mapping[str, tuple[str, ...]]
) -> dict[str, str]:
    choices = {}
    for key, values in options.items():
        value = query.get(key, values[0])
        choices[key] = value if value in values else values[0]
    if choices.get("Previous step") == MCP_LOOKUP:
        choices["MCP server"] = "Release desk"
    return choices


@app.get("/logotype.png", include_in_schema=False)
def logotype() -> FileResponse:
    return FileResponse(BACKEND.parent / "web/public/logotype.png")


@app.get("/", response_class=HTMLResponse)
async def viewer(
    request: Request,
    harness: Literal["chat", "research"] = "chat",
    stage: int = Query(0, ge=0),
    final: bool = False,
    setting: str | None = None,
) -> HTMLResponse:
    is_chat = harness == "chat"
    stages = STAGES if is_chat else RESEARCH_STAGES
    if stage >= len(stages):
        raise HTTPException(422, detail="Unknown stage for the selected harness")
    build = preview if is_chat else research_preview
    source_groups = SOURCES if is_chat else RESEARCH_SOURCES
    graph_groups = [
        {
            key: options
            for key, options in group.items()
            if key not in ENABLED_VALUES and key != "Code mode"
        }
        for _, _, group in stages
    ]
    options = {key: values for _, _, group in stages for key, values in group.items()}
    choices = selected_choices(request.query_params, options)
    defaults = {key: values[0] for key, values in options.items()}
    overrides = {key: value for key, value in choices.items() if value != defaults[key]}
    sample_flows = SAMPLE_FLOWS if is_chat else RESEARCH_FLOWS
    scenario = {key: value for key, value in overrides.items() if key != "Code mode"}

    def sample_path_url(path: SamplePath) -> str:
        params = {"stage": str(path.stage), **path.settings}
        if is_chat and "Code mode" in overrides:
            params["Code mode"] = overrides["Code mode"]
        if not is_chat:
            params["harness"] = harness
        if path.final_tools:
            params["final"] = "true"
        return "?" + urlencode(params) + ("#tools" if path.final_tools else "")

    active_flow, active_path = next(
        (
            (flow, path)
            for flow in sample_flows
            for path in flow.paths
            if path.settings == scenario
        ),
        (None, None),
    )
    stage_settings = graph_groups[stage]
    selected_setting = (
        setting if setting in stage_settings else next(iter(stage_settings))
    )

    def path_url(
        *,
        stage: int,
        setting: str | None = None,
        changes: Mapping[str, str] | None = None,
        final: bool = final,
    ) -> str:
        params = {"stage": str(stage)}
        if not is_chat:
            params["harness"] = harness
        if setting is not None and setting in graph_groups[stage]:
            params["setting"] = setting
        if final:
            params["final"] = "true"
        params.update(overrides)
        if (
            changes
            and changes.get("MCP server") == "Off"
            and params.get("Previous step") == MCP_LOOKUP
        ):
            params.pop("Previous step")
        for key, value in (changes or {}).items():
            if value == defaults[key]:
                params.pop(key, None)
            else:
                params[key] = value
        return "?" + urlencode(params)

    trace = Trace(count=True, trace=False)
    # Complete the synchronous preview in this local server before handling another request.
    viewed_stage = len(stages) - 1 if final else stage
    messages, tools, config, options = trace.runfunc(build, viewed_stage, choices)
    counts = trace.results().counts
    sources = []
    for func in source_groups[viewed_stage]:
        lines, start = inspect.getsourcelines(func)
        path = inspect.getfile(func)
        sources.append(
            (
                func.__name__,
                Path(path).relative_to(BACKEND),
                [
                    (number, line.rstrip(), (path, number) in counts)
                    for number, line in enumerate(lines, start)
                ],
            )
        )
    rendered = message_payloads(messages)
    definitions = [
        tool.definition if isinstance(tool, AgentTool) else tool.tool_definition()
        for tool in tools
    ]
    request_fields: dict[str, JsonValue] = {
        "model": config.model_name,
        "messages": list(rendered),
        "temperature": config.temperature,
    }
    if options.max_tokens is not None:
        request_fields["max_tokens"] = options.max_tokens
    if definitions:
        request_fields["tools"] = list(serialize_tools(definitions))
        request_fields["tool_choice"] = options.model_dump(mode="json")["tool_choice"]
        request_fields["parallel_tool_calls"] = True
    changes = []
    if viewed_stage:
        previous = message_payloads(build(viewed_stage - 1, choices)[0])
        changes = list(
            unified_diff(
                message_lines(previous),
                message_lines(rendered),
                fromfile=stages[viewed_stage - 1][0],
                tofile=stages[viewed_stage][0],
                n=1,
                lineterm="",
            )
        )
    code_tool = next((tool for tool in tools if isinstance(tool, CodeModeTool)), None)
    return HTMLResponse(
        TEMPLATES.get_template("viewer.html").render(
            stages=stages,
            harness=harness,
            chat_url="?",
            research_url="?harness=research",
            sample_path_url=sample_path_url,
            path_url=path_url,
            selected_setting=selected_setting,
            graph_groups=graph_groups,
            enabled_values=ENABLED_VALUES,
            toggle_group={
                key: options
                for key, options in stages[stage][2].items()
                if key in ENABLED_VALUES
            },
            stage=stage,
            final=final,
            choices=choices,
            overrides=overrides,
            sample_flows=sample_flows,
            active_flow=active_flow,
            active_path=active_path,
            sources=sources,
            messages=rendered,
            called_names={
                call.id: call.function.name
                for message in messages
                if isinstance(message, RequestAssistantMessage)
                for call in message.tool_calls or []
            },
            request_fields=request_fields,
            config=config,
            options=options,
            message_keys=[
                hashlib.sha256(json.dumps(message, sort_keys=True).encode()).hexdigest()
                for message in rendered
            ],
            changes=changes,
            viewed_stage=viewed_stage,
            company_line=COMPANY_NAME_BLOCK.format(company_name=COMPANY_NAME).strip(),
            definitions=[
                definition.model_dump(mode="json") for definition in definitions
            ],
            code_tool_name=code_tool.name if code_tool else None,
            search_function=code_tool.shape.search_name if code_tool else None,
            function_groups={
                exposure.value: [
                    (
                        code_tool.called_name(inner.name),
                        inner.tool_definition().model_dump(mode="json"),
                    )
                    for inner in sorted(code_tool.inner_tools, key=tool_order)
                    if inner.code_mode_exposure == exposure
                ]
                for exposure in (CodeModeExposure.IMMEDIATE, CodeModeExposure.DEFERRED)
            }
            if code_tool
            else {},
        )
    )
