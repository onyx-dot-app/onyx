"""Serialize paused-run state and validate it against saved chat history during restoration."""

import hashlib
import json
from collections.abc import Mapping

from pydantic import BaseModel, JsonValue, TypeAdapter, ValidationError

from onyx.agents.compaction import is_input_context
from onyx.agents.models import (
    AgentState,
    ExecutionCheckpoint,
    InputMessageMetadata,
    RunProgress,
    RunState,
    RunStatus,
)
from onyx.agents.tools import HumanToolAnswer
from onyx.chat.models import (
    ChatCodeModeResult,
    ChatInputMetadata,
    ChatMessageMetadata,
    ChatSearchResult,
    CheckpointBinding,
    CheckpointPayload,
    CheckpointToolAnswer,
    MessagePayload,
    MessageRendering,
    PromptMetadata,
    ResponseCheckpoint,
    ResponseRecord,
    ToolApprovalDenial,
)
from onyx.chat.research_models import ResearchMessageMetadata
from onyx.chat.response import response_snapshot
from onyx.db.models import SAVED_TOOL_RESULT_TYPES
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.models import Message, ToolResult, ToolResultFields
from onyx.tools.file_snapshot import SavedLoadedFile
from onyx.tools.models import ToolOptions
from onyx.tools.tool_implementations.sandbox.models import BrowserTarget
from onyx.tools.tool_implementations.search.models import SearchPlanningResult
from onyx.utils.postgres_sanitization import sanitize_json_like

_JSON_OBJECT = TypeAdapter(dict[str, JsonValue])
_SAVED_IMAGES = TypeAdapter(list[SavedLoadedFile])


class CheckpointVersionError(ValueError):
    """Saved data does not match what the running code reads or hashes."""


CHECKPOINT_PAYLOAD_TYPES: dict[str, type[BaseModel]] = {
    "agent.input.v1": InputMessageMetadata,
    "chat.input.v1": ChatInputMetadata,
    "prompt.metadata.v1": PromptMetadata,
    "chat.metadata.v1": ChatMessageMetadata,
    "chat.rendering.v1": MessageRendering,
    "chat.tool_approval_denial.v1": ToolApprovalDenial,
    "chat.search.v1": ChatSearchResult,
    "chat.code_mode.v1": ChatCodeModeResult,
    "search.planning.v1": SearchPlanningResult,
    "research.metadata.v1": ResearchMessageMetadata,
    **{
        f"result.{kind.model_fields['type'].default}.v1": kind
        for kind in SAVED_TOOL_RESULT_TYPES
    },
}


def _dump(model: BaseModel, *, exclude: set[str] | None = None) -> dict[str, JsonValue]:
    return _JSON_OBJECT.validate_python(model.model_dump(mode="json", exclude=exclude))


def _object(value: JsonValue) -> dict[str, JsonValue]:
    return _JSON_OBJECT.validate_python(value)


class CheckpointSerializer:
    """Serialize execution progress and application models with stable type tags.

    Only registered models can be reconstructed from saved data.
    """

    def __init__(self, payload_types: Mapping[str, type[BaseModel]]) -> None:
        self._types = dict(payload_types)
        if len(set(self._types.values())) != len(self._types):
            raise ValueError("Each payload type must have one stable tag")
        self._tags = {value: key for key, value in self._types.items()}

    def encode_payload(self, value: BaseModel | None) -> JsonValue:
        if value is None:
            return None
        tag = self._tags.get(type(value))
        if tag is None:
            raise ValueError("Checkpoint contains an unregistered payload type")
        if isinstance(value, PromptMetadata):
            # Files are reloaded by ID; checkpoint JSON must not contain image bytes.
            data = _dump(value, exclude={"image_files"})
            data["image_files"] = (
                [_dump(SavedLoadedFile.capture(file)) for file in value.image_files]
                if value.image_files is not None
                else None
            )
        else:
            data = _dump(value)
        return _dump(CheckpointPayload(tag=tag, value=data))

    def decode_payload(self, value: JsonValue) -> BaseModel | None:
        if value is None:
            return None
        payload = CheckpointPayload.model_validate(value)
        schema = self._types.get(payload.tag)
        if schema is None:
            raise CheckpointVersionError(
                f"Unknown checkpoint payload tag: {payload.tag}"
            )
        if schema is PromptMetadata:
            images = payload.value.pop("image_files", None)
            metadata = PromptMetadata.model_validate(payload.value)
            metadata.image_files = (
                [file.restore() for file in _SAVED_IMAGES.validate_python(images)]
                if images is not None
                else None
            )
            return metadata
        return schema.model_validate(payload.value)

    def encode_message(self, message: Message | ToolResult) -> dict[str, JsonValue]:
        """Encode a message or answer result with registered feature payloads."""
        data = _dump(message, exclude={"metadata", "details", "cacheable"})
        data["metadata"] = self.encode_payload(message.metadata)
        data["cacheable"] = message.cacheable
        if isinstance(message, ToolResultFields):
            data["details"] = self.encode_payload(message.details)
        return data

    def _decode_tool_result(self, value: JsonValue) -> ToolResult:
        raw = _object(value)
        metadata = raw.pop("metadata", None)
        details = raw.pop("details", None)
        result = ToolResult.model_validate(raw)
        result.metadata = self.decode_payload(metadata)
        result.details = self.decode_payload(details)
        return result

    def encode_answer(self, answer: HumanToolAnswer) -> dict[str, JsonValue]:
        data = _dump(answer, exclude={"result"})
        data["result"] = None
        if answer.result is not None:
            data["result"] = self.encode_message(answer.result)
        return data

    def decode_answer(self, value: JsonValue) -> HumanToolAnswer:
        encoded = CheckpointToolAnswer.model_validate(value)
        return HumanToolAnswer(
            request_id=encoded.request_id,
            decision=encoded.decision,
            result=self._decode_tool_result(encoded.result)
            if encoded.result is not None
            else None,
            standing=encoded.standing,
        )

    def encode_progress(self, progress: RunProgress) -> dict[str, JsonValue]:
        data = _dump(progress, exclude={"human_tool_answers"})
        data["human_tool_answers"] = {
            key: self.encode_answer(answer)
            for key, answer in progress.human_tool_answers.items()
        }
        return data

    def decode_progress(self, value: JsonValue) -> RunProgress:
        raw = _object(value)
        answers = raw.pop("human_tool_answers", {})
        progress = RunProgress.model_validate(raw)
        progress.human_tool_answers = {
            key: self.decode_answer(answer) for key, answer in _object(answers).items()
        }
        return progress


def _digested(message: Message) -> Message:
    """`message` without the file list of its chat context change. A version
    from before that list drops it when it loads the history, and must still
    find the digest of a run that this version paused."""
    metadata = message.metadata
    if (
        not isinstance(metadata, ChatMessageMetadata)
        or metadata.context is None
        or metadata.context.snapshot.files is None
    ):
        return message
    change = metadata.context
    snapshot = change.snapshot.model_copy(update={"files": None})
    return message.model_copy(
        update={
            "metadata": metadata.model_copy(
                update={"context": change.model_copy(update={"snapshot": snapshot})}
            )
        }
    )


def _digest(context: AgentState, serializer: CheckpointSerializer) -> str:
    content = "\n".join(
        # The serializer preserves typed metadata that BaseMessage excludes from
        # JSON. Digests hash what PostgreSQL keeps, so stored history matches.
        json.dumps(
            sanitize_json_like(serializer.encode_message(_digested(message))),
            sort_keys=True,
            separators=(",", ":"),
        )
        for message in context.messages
    )
    return hashlib.sha256(content.encode()).hexdigest()


def _response_digest(response: ResponseRecord) -> str:
    return hashlib.sha256(
        json.dumps(
            sanitize_json_like(
                {
                    "steps": [step.model_dump(mode="json") for step in response.steps],
                    "answer_step_index": response.answer_step_index,
                    "input": [
                        # The question is durable; attachment, skill and request context live in the checkpoint.
                        item.model_dump(mode="json")
                        for item in [
                            message
                            for message in response.input_messages
                            if not is_input_context(message)
                        ][-1:]
                    ],
                }
            ),
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()


def _serialized_run_state(
    state: RunState, serializer: CheckpointSerializer
) -> dict[str, JsonValue]:
    data = _dump(state, exclude={"input_messages", "steps", "progress"})
    data["steps"] = [
        {
            "input_messages": [
                serializer.encode_message(message) for message in step.input_messages
            ],
            "message": serializer.encode_message(step.message),
            "generation_status": step.generation_status.value,
            "tools": {
                call_id: {
                    "status": execution.status.value,
                    "result": serializer.encode_message(execution.result)
                    if execution.result is not None
                    else None,
                }
                for call_id, execution in step.tools.items()
            },
        }
        for step in state.steps
    ]
    data["input_messages"] = [
        serializer.encode_message(item) for item in state.input_messages
    ]
    data["progress"] = (
        serializer.encode_progress(state.progress)
        if state.progress is not None
        else None
    )
    return data


def serialize_checkpoint(
    checkpoint: ExecutionCheckpoint,
    response: ResponseRecord,
    binding: CheckpointBinding,
    *,
    model_configuration_id: int | None = None,
    temperature: float | None = None,
    tool_options: ToolOptions | None = None,
    browser_target: BrowserTarget | None = None,
    tool_family: ToolFamily | None = None,
) -> ResponseCheckpoint:
    """Build resume data for storage alongside the response and verify it can reconstruct the run."""
    snapshot = checkpoint.run_state
    if snapshot.status != RunStatus.SUSPENDED or snapshot.progress is None:
        raise ValueError("Checkpoint requires a safely suspended run")
    if snapshot.child_runs:
        raise ValueError("Save each child response independently before checkpointing")
    if snapshot.run_id != response.run_id or binding.response_id != response.run_id:
        raise ValueError("Checkpoint belongs to another response")
    serializer = CheckpointSerializer(CHECKPOINT_PAYLOAD_TYPES)

    def payload(message: Message) -> MessagePayload:
        return MessagePayload(
            metadata=serializer.encode_payload(message.metadata),
            details=serializer.encode_payload(message.details)
            if isinstance(message, ToolResultFields)
            else None,
            cacheable=message.cacheable,
        )

    data = ResponseCheckpoint(
        history_digest=_digest(checkpoint.agent_state, serializer),
        response_digest=_response_digest(response),
        binding=binding,
        revision=snapshot.revision,
        progress=serializer.encode_progress(snapshot.progress),
        compaction_checkpoint=snapshot.checkpoint.model_copy(deep=True)
        if snapshot.checkpoint is not None
        else None,
        request_params=snapshot.request_params,
        message_payloads=[payload(message) for message in snapshot.messages],
        input_messages=snapshot.input_messages,
        input_payloads=[payload(message) for message in snapshot.input_messages],
        model_configuration_id=model_configuration_id,
        temperature=temperature,
        tool_options=tool_options,
        browser_target=browser_target,
        tool_family=tool_family,
    )
    restored = _restore_checkpoint_state(
        data, response, checkpoint.agent_state, serializer
    )
    if _serialized_run_state(restored.run_state, serializer) != _serialized_run_state(
        snapshot, serializer
    ):
        raise ValueError("Response history cannot reconstruct this checkpoint")
    return data


def deserialize_checkpoint(
    data: ResponseCheckpoint,
    response: ResponseRecord,
    context: AgentState,
    binding: CheckpointBinding,
) -> ExecutionCheckpoint:
    """Validate saved resume data against the selected history and rebuild execution state."""
    serializer = CheckpointSerializer(CHECKPOINT_PAYLOAD_TYPES)
    if _digest(context, serializer) != data.history_digest:
        raise CheckpointVersionError("Checkpoint history changed")
    if _response_digest(response) != data.response_digest:
        raise CheckpointVersionError("Checkpoint response changed")
    if data.binding != binding or binding.response_id != response.run_id:
        raise ValueError("Checkpoint does not match the selected context")
    try:
        return _restore_checkpoint_state(data, response, context, serializer)
    except ValidationError as error:
        raise CheckpointVersionError("Checkpoint data changed shape") from error


def _restore_checkpoint_state(
    data: ResponseCheckpoint,
    response: ResponseRecord,
    context: AgentState,
    serializer: CheckpointSerializer,
) -> ExecutionCheckpoint:
    snapshot = response_snapshot(response)
    snapshot.input_messages = [
        message.model_copy(deep=True) for message in data.input_messages
    ]
    snapshot.status = RunStatus.SUSPENDED
    snapshot.revision = data.revision
    snapshot.progress = serializer.decode_progress(data.progress)
    snapshot.request_params = data.request_params
    # Truncation cutoffs belong to suspended execution; they have no SUMMARY row.
    snapshot.checkpoint = (
        data.compaction_checkpoint.model_copy(deep=True)
        if data.compaction_checkpoint is not None
        else None
    )

    def restore_payloads(
        messages: list[Message], payloads: list[MessagePayload]
    ) -> None:
        if len(messages) != len(payloads):
            raise CheckpointVersionError("Checkpoint message boundaries changed")
        for message, payload in zip(messages, payloads, strict=True):
            message.metadata = serializer.decode_payload(payload.metadata)
            message.cacheable = payload.cacheable
            if isinstance(message, ToolResultFields):
                message.details = serializer.decode_payload(payload.details)
            elif payload.details is not None:
                raise ValueError("Only tool results can have tool details")

    restore_payloads(snapshot.messages, data.message_payloads)
    restore_payloads(snapshot.input_messages, data.input_payloads)
    return ExecutionCheckpoint(agent_state=context.snapshot(), run_state=snapshot)
