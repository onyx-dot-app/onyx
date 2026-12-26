"""Random chats with changing files: after the list at the start and each later
reminder, every request offers exactly the chat's current files."""

import json
import random
import re
from collections import Counter
from collections.abc import Sequence
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from onyx.agents.models import AgentState, CompactionCheckpoint, RunStatus
from onyx.agents.tools import (
    HumanToolAnswer,
    InputDecision,
    InputMode,
    PendingToolInput,
    ToolInvocation,
    ToolOutcome,
)
from onyx.chat import context_snapshot
from onyx.chat.agent import ChatFeature
from onyx.chat.checkpoint import CHECKPOINT_PAYLOAD_TYPES
from onyx.chat.files import build_session_files_prompt
from onyx.chat.models import CheckpointBinding
from onyx.chat.restoration import restore_chat_agent
from onyx.context.models import UserInfo, UserMemoryContext
from onyx.file_store.models import (
    ExtractedContextFiles,
    SessionFile,
    SessionFileSource,
)
from onyx.llm.interfaces import GenerationContext
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.model_response import (
    ChatCompletionDeltaToolCall,
    Delta,
    ResponseFunctionCall,
)
from onyx.llm.models import (
    AssistantMessage,
    GenerationRequest,
    Message,
    TextContent,
    ToolResult,
    UserMessage,
)
from onyx.prompts.constants import SYSTEM_REMINDER_TAG_OPEN
from onyx.tools.constants import EXECUTE_CODE_TOOL_NAME
from onyx.tools.models import ToolContext
from onyx.tracing.flows import LLMFlow
from tests.unit.onyx.agents.checkpoint_storage import CheckpointStorage
from tests.unit.onyx.agents.fakes import ScriptedLLM
from tests.unit.onyx.tools.code_mode.fakes import FakeTool

_CHAT_ID = UUID("00000000-0000-0000-0000-0000000000c1")
_LISTED = 40
# Room for about three turns of `_TURN_WORDS`, so a long chat is compacted.
_WINDOW = 16_000
_TURN_WORDS = 3_000
# Each name gets its own tag, so a request that still holds an old name shows.
_NAMES = (
    "report {}.txt",
    "a - b: c (chat) {}.md",
    "two  words {}.pdf",
    "<b> {}.html",
    "ü {}.csv",
    'a "quote" {}.txt',
)
_TAG = re.compile(r"x[0-9a-f]{8}")

Files = dict[str, str]


@pytest.fixture(autouse=True)
def _setup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("onyx.chat.prompt_utils.get_company_context", lambda: None)
    monkeypatch.setattr("onyx.chat.files.SESSION_FILE_LIST_MAX_FILES", _LISTED)


class _SummarizingLLM(ScriptedLLM):
    """Answers a compaction with a summary, or fails, which cuts old turns."""

    summary_fails = False
    summaries = 0

    def invoke(
        self, request: GenerationRequest, context: GenerationContext | None = None
    ) -> AssistantMessage:
        if context is None or context.flow != LLMFlow.CHAT_HISTORY_SUMMARIZATION:
            return super().invoke(request, context)
        self.summaries += 1
        if self.summary_fails:
            raise RuntimeError("The summary failed")
        return AssistantMessage(content=[TextContent(text="Earlier work.")])


def session_files(files: Files) -> list[SessionFile]:
    return [
        SessionFile(file_id=file_id, filename=name, source=SessionFileSource.CHAT)
        for file_id, name in files.items()
    ]


def offered(texts: Sequence[str]) -> Files | int:
    """What a request offers when it is read from start to end: the files by
    ID, or only their count."""
    current: Files | int = {}
    for text in texts:
        heading = None
        for line in text.split("\n"):
            if line == "# Files in this chat":
                current, heading = {}, "list"
            elif line.startswith("This chat has "):
                current = int(line.split()[3])
            elif line == context_snapshot.FILES_ADDED:
                heading = "added"
            elif not line.startswith("- "):
                if not line:
                    heading = None
            elif heading is not None:
                assert isinstance(current, dict)
                file_id, _, name = line[2:].partition(": ")
                name = name.removesuffix(" (chat)")
                if text.startswith(SYSTEM_REMINDER_TAG_OPEN):
                    name = json.loads(name.replace("&lt;", "<"))
                assert file_id not in current
                current[file_id] = name
    return current


def expected(files: Files) -> Files | int:
    if len(files) > _LISTED:
        return len(files)
    return {file_id: " ".join(name.split()) for file_id, name in files.items()}


def _call(name: str, arguments: str, call_id: str) -> Delta:
    return Delta(
        tool_calls=[
            ChatCompletionDeltaToolCall(
                index=0,
                id=call_id,
                function=ResponseFunctionCall(name=name, arguments=arguments),
            )
        ]
    )


class Turn:
    """One agent run of a chat."""

    def __init__(
        self,
        history: list[Message],
        checkpoint: CompactionCheckpoint | None,
        files: Files,
        *,
        family: ToolFamily = ToolFamily.OPENAI,
        code_mode: bool = True,
        steps: int = 1,
        pauses: bool = False,
        words: int = 5,
        subagent: bool = False,
        summary_fails: bool = False,
        memory: str = "- Tea.",
        number: int = 0,
    ) -> None:
        self.asked = False

        def ask(_invocation: ToolInvocation, _context: ToolContext) -> ToolOutcome:
            if pauses and not self.asked:
                self.asked = True
                return PendingToolInput(
                    request_id="ask", prompt="Go on?", mode=InputMode.RESULT
                )
            return ToolResult(content="ok")

        tools = [FakeTool("ask", ask)]
        tool_call = (
            (EXECUTE_CODE_TOOL_NAME, '{"code": "x = 1"}')
            if code_mode and not pauses
            else ("ask", '{"value": "x"}')
        )
        code_mode = code_mode and not pauses
        self.llm = _SummarizingLLM(
            [_call(*tool_call, f"call-{number}-{step}") for step in range(steps)]
            + [Delta(content="Done.")],
            max_input_tokens=_WINDOW,
            family=family,
        )
        self.llm.summary_fails = summary_fails
        feature = ChatFeature(
            messages=history,
            tools=list(tools),
            code_mode=code_mode,
            custom_agent_prompt="Task prompt.",
            base_system_prompt="Base.",
            context_files=ExtractedContextFiles(
                file_texts=[],
                image_files=[],
                use_as_search_filter=False,
                total_token_count=0,
                file_metadata=[],
                uncapped_token_count=None,
            ),
            persona=None,
            user_memory_context=UserMemoryContext(
                user_info=UserInfo(name="Ada"), memory_index=memory
            ),
            llm=self.llm,
            reminders_enabled=False,
            is_subagent=subagent,
            session_files_prompt=build_session_files_prompt(
                _CHAT_ID, session_files(files)
            ),
        )
        agent = feature.agent(AgentState(messages=history, checkpoint=checkpoint))
        question = f"Question {number}: " + "word " * words
        run = agent.start(
            max_steps=steps + 1,
            background=False,
            messages=[UserMessage(content=question)],
        )
        if pauses:
            assert run.status == RunStatus.SUSPENDED
            captured = run.capture()
            storage = CheckpointStorage(CHECKPOINT_PAYLOAD_TYPES)
            saved = storage.load(
                storage.save(
                    captured.run_state,
                    captured.agent_state,
                    CheckpointBinding(
                        tenant_id="tenant", response_id=captured.run_state.run_id
                    ),
                )
            )
            agent = restore_chat_agent(
                saved,
                0,
                llm=self.llm,
                tools=list(tools),
                user_identity=None,
                subagent_factory=lambda _depth: pytest.fail("No agent tools"),
            )
            run = agent.resume(saved.run_state)
            run.submit(
                HumanToolAnswer(
                    request_id="ask",
                    decision=InputDecision.RESULT,
                    result=ToolResult(content="yes"),
                )
            )
        run.result(timeout=20)
        assert run.wait_for_idle(20)
        self.history = agent.state.messages
        self.checkpoint = agent.state.checkpoint

    @property
    def requests(self) -> list[list[str]]:
        return [
            [str(message.content) for message in request["prompt"]]
            for request in self.llm.requests
        ]


def aged(history: list[Message]) -> list[Message]:
    """`history` after its prompt cache expired."""
    return [
        message.model_copy(
            update={
                "request": message.request.model_copy(
                    update={"sent_at": message.request.sent_at - timedelta(hours=1)}
                )
            }
        )
        if isinstance(message, AssistantMessage) and message.request is not None
        else message
        for message in history
    ]


def new_name(rng: random.Random) -> str:
    return rng.choice(_NAMES).format(f"x{rng.getrandbits(32):08x}")


def identities(files: Files) -> set[str]:
    """The IDs of `files` and the tags of their names."""
    return {*files, *_TAG.findall("\n".join(files.values()))}


def change_files(rng: random.Random, files: Files, removed: Files) -> Files:
    """`files` after one user or tool action; `removed` keeps files that can
    come back with their ID."""
    files = dict(files)
    action = rng.choice(["add", "add", "remove", "replace", "back", "rename", "many"])
    new_id = str(UUID(int=rng.getrandbits(128)))
    if action == "add":
        files[new_id] = new_name(rng)
    elif action == "back" and removed:
        file_id = rng.choice(sorted(removed))
        files[file_id] = removed.pop(file_id)
    elif action == "many":
        count = rng.choice([1, 30, _LISTED, _LISTED + 1, _LISTED + 5])
        while len(files) < count:
            files[str(UUID(int=rng.getrandbits(128)))] = new_name(rng)
        for file_id in rng.sample(sorted(files), len(files) - count):
            removed[file_id] = files.pop(file_id)
    elif files:
        file_id = rng.choice(sorted(files))
        name = files.pop(file_id)
        if action == "remove":
            removed[file_id] = name
        elif action == "replace":
            files[new_id] = name
        else:
            files[file_id] = new_name(rng)
    return files


def random_chat(seed: int, seen: Counter[str], turns: int = 10) -> None:
    rng = random.Random(seed)
    code_mode = rng.random() < 0.5
    family = rng.choice([ToolFamily.OPENAI, ToolFamily.CLAUDE])
    removed: Files = {}
    every: set[str] = set()
    # Each point of the chat's branches: its history, checkpoint and files.
    points: list[tuple[list[Message], CompactionCheckpoint | None, Files]] = [
        ([], None, {})
    ]
    subagent: tuple[list[Message], CompactionCheckpoint | None] = ([], None)
    for number in range(turns):
        # The last point goes on; an earlier one is a regeneration or a branch.
        point = points[-1] if rng.random() < 0.75 else rng.choice(points)
        seen["branch or regenerate"] += point is not points[-1]
        history, checkpoint, files = point
        for _ in range(rng.choice([0, 0, 1, 1, 2])):
            files = change_files(rng, files, removed)
            every |= identities(files)
        if rng.random() < 0.15:
            history = aged(history)
            seen["cache expired"] += 1
        options: dict[str, Any] = {
            "code_mode": code_mode,
            "steps": rng.choice([0, 1, 1, 3]),
            "words": rng.choice([5, _TURN_WORDS]),
            "summary_fails": rng.random() < 0.3,
            "memory": rng.choice(["- Tea.", "- Tea.", "- Coffee."]),
            "number": number,
        }
        options["pauses"] = options["steps"] > 0 and rng.random() < 0.2
        families = [family]
        if rng.random() < 0.2:
            families = [ToolFamily.OPENAI, ToolFamily.CLAUDE]
            seen["multi-model"] += 1
        runs = [Turn(history, checkpoint, files, family=f, **options) for f in families]
        if rng.random() < 0.3:
            child = Turn(*subagent, files, family=family, subagent=True, **options)
            subagent = child.history, child.checkpoint
            runs.append(child)
            seen["subagent"] += 1
        for run in runs:
            assert run.requests
            for request in run.requests:
                assert offered(request) == expected(files), (seed, number)
                # The provider gets no ID or name of a file that is gone.
                body = "\n".join(request)
                assert not [
                    text for text in every - identities(files) if text in body
                ], (seed, number)
            seen["requests"] += len(run.requests)
            seen["paused"] += options["pauses"]
            seen["told in a reminder"] += any(
                context_snapshot.FILES_ADDED in text for text in run.requests[-1]
            )
            if run.llm.summaries:
                seen["cut" if options["summary_fails"] else "compacted"] += 1
        preferred = runs[rng.randrange(len(families))]
        points.append((preferred.history, preferred.checkpoint, files))
        seen["over the limit"] += len(files) > _LISTED


def test_every_request_offers_exactly_the_current_files() -> None:
    seen: Counter[str] = Counter()
    for seed in range(26):
        random_chat(seed, seen, turns=8)
    # The seeds reach each kind of flow.
    for flow in (
        "branch or regenerate",
        "cache expired",
        "compacted",
        "cut",
        "multi-model",
        "over the limit",
        "paused",
        "subagent",
        "told in a reminder",
    ):
        assert seen[flow] >= 3, (flow, seen)


def test_a_cut_of_old_turns_leaves_one_list_and_no_reminder() -> None:
    """The turn needs no more room than with a list of the current files only."""
    first = Turn([], None, {"1": "a.txt"}, words=_WINDOW // 2)
    files = {"1": "a.txt", "2": "b.txt"}
    warm = Turn(first.history, None, files, steps=0, number=1)
    assert any(context_snapshot.FILES_ADDED in text for text in warm.requests[0])
    cut = Turn(
        first.history,
        None,
        files,
        steps=0,
        words=_WINDOW // 2,
        summary_fails=True,
        number=1,
    )
    [request] = cut.requests
    assert cut.checkpoint is not None
    assert offered(request) == files
    assert not any(SYSTEM_REMINDER_TAG_OPEN in text for text in request)
