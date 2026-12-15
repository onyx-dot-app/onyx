"""Scripted OpenAI-compatible chat-completions and image server for integration
tests."""

import json
import os
import threading
import time
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse

from tests.integration.mock_services.mock_llm_server.models import (
    Conversation,
    RecordedMessage,
    RecordedRequest,
    Reply,
    Script,
    ScriptState,
    ToolCall,
)

MAX_RECORDED_REQUESTS = 1000
_COMPLETION_ID = "chatcmpl-mock"
_FRAGMENTS = 3
_GATE_TIMEOUT_S = 60
_GATE_HEARTBEAT_INTERVAL_S = 0.25
# An 8x8 blue PNG.
_IMAGE_B64 = "iVBORw0KGgoAAAANSUhEUgAAAAgAAAAICAIAAABLbSncAAAAFElEQVR4nGNkYPjPgA0wYRUdtBIAy0MBD1YkjLoAAAAASUVORK5CYII="


@dataclass
class _Entry:
    script: Script
    cursors: dict[int, int] = field(default_factory=dict)
    requests: deque[RecordedRequest] = field(
        default_factory=lambda: deque(maxlen=MAX_RECORDED_REQUESTS)
    )
    gates: dict[str, threading.Event] = field(default_factory=dict)


def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            str(part.get("text", ""))
            for part in content
            if isinstance(part, dict) and part.get("type") == "text"
        )
    return ""


def _arguments(raw: Any) -> dict[str, Any]:
    try:
        parsed = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _parse_message(raw: dict[str, Any]) -> RecordedMessage:
    return RecordedMessage(
        role=str(raw.get("role", "")),
        content=_content_text(raw.get("content")),
        tool_call_id=raw.get("tool_call_id"),
        tool_calls=[
            ToolCall(
                id=str(call.get("id", "")),
                name=str((call.get("function") or {}).get("name", "")),
                arguments=_arguments((call.get("function") or {}).get("arguments")),
            )
            for call in raw.get("tool_calls") or []
        ],
    )


def _parse_request(body: dict[str, Any]) -> RecordedRequest:
    tool_choice = body.get("tool_choice")
    return RecordedRequest(
        messages=[_parse_message(m) for m in body.get("messages") or []],
        tools=[
            str((tool.get("function") or {}).get("name", ""))
            for tool in body.get("tools") or []
        ],
        tool_choice=tool_choice if isinstance(tool_choice, (str, dict)) else None,
        body=body,
    )


def _allows_tool_free(conversation: Conversation, reply: Reply) -> bool:
    return conversation.conditions.has_tools is False or (
        reply.conditions is not None and reply.conditions.has_tools is False
    )


def _response_key(reply: Reply) -> str:
    return reply.model_dump_json(include={"reasoning", "text", "tool_calls"})


def _serve(entry: _Entry, request: RecordedRequest) -> Reply | None:
    candidates: list[tuple[int, int, Reply]] = []
    for conversation_index, conversation in enumerate(entry.script.conversations):
        cursor = entry.cursors.get(conversation_index, 0)
        if cursor >= len(conversation.replies):
            continue
        reply = conversation.replies[cursor]
        if request.is_tool_free and not _allows_tool_free(conversation, reply):
            continue
        if not conversation.conditions.matches(request):
            continue
        if reply.conditions is not None and not reply.conditions.matches(request):
            continue
        candidates.append((conversation_index, cursor, reply))

    if len({_response_key(reply) for _, _, reply in candidates}) > 1:
        conversations = entry.script.conversations
        names = ", ".join(
            f"'{conversations[ci].name}' reply {i}" for ci, i, _ in candidates
        )
        request.error = f"ambiguous: {names}"
        return None
    if candidates:
        conversation_index, cursor, reply = candidates[0]
        entry.cursors[conversation_index] = cursor + 1
        request.conversation = entry.script.conversations[conversation_index].name
        request.reply_index = cursor
        return reply
    if entry.script.default_reply is not None:
        request.used_default_reply = True
        return entry.script.default_reply
    request.error = "no reply matched"
    return None


def _pending_required(entry: _Entry) -> list[str]:
    return [
        f"conversation '{conversation.name}' reply {index}"
        for conversation_index, conversation in enumerate(entry.script.conversations)
        for index, reply in enumerate(conversation.replies)
        if index >= entry.cursors.get(conversation_index, 0) and reply.required
    ]


def _fragments(text: str, count: int = _FRAGMENTS) -> list[str]:
    size = max(1, -(-len(text) // count))
    return [text[i : i + size] for i in range(0, len(text), size)]


def _usage(body: dict[str, Any], reply: Reply) -> dict[str, int]:
    prompt_tokens = max(1, len(json.dumps(body.get("messages") or [])) // 4)
    completion = (reply.text or "") + (reply.reasoning or "")
    completion += "".join(json.dumps(call.arguments) for call in reply.tool_calls)
    completion_tokens = max(1, len(completion) // 4)
    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": prompt_tokens + completion_tokens,
    }


def _finish_reason(reply: Reply) -> str:
    return "tool_calls" if reply.tool_calls else "stop"


def _chunk(model: str, choices: list[dict[str, Any]], **extra: Any) -> str:
    body = {
        "id": _COMPLETION_ID,
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": model,
        "choices": choices,
        **extra,
    }
    return f"data: {json.dumps(body)}\n\n"


def _delta(model: str, delta: dict[str, Any], finish: str | None = None) -> str:
    return _chunk(model, [{"index": 0, "delta": delta, "finish_reason": finish}])


def _sse(
    reply: Reply,
    body: dict[str, Any],
    gate: threading.Event | None = None,
    recorded: RecordedRequest | None = None,
) -> Iterator[str]:
    model = str(body.get("model", ""))
    if reply.first_chunk_delay_s:
        time.sleep(reply.first_chunk_delay_s)  # test-flakes: allow mock latency
    yield _delta(model, {"role": "assistant", "content": ""})
    for piece in _fragments(reply.reasoning or ""):
        yield _delta(model, {"reasoning_content": piece})
    text_fragments = reply.text_fragments or _FRAGMENTS
    for index, piece in enumerate(_fragments(reply.text or "", text_fragments)):
        if index == 0 and recorded is not None:
            recorded.first_text_at = time.monotonic()
        yield _delta(model, {"content": piece})
        if index == 0 and gate is not None:
            deadline = time.monotonic() + _GATE_TIMEOUT_S
            while not gate.wait(
                min(_GATE_HEARTBEAT_INTERVAL_S, _GATE_TIMEOUT_S)
                if reply.heartbeat_while_paused
                else _GATE_TIMEOUT_S
            ):
                if time.monotonic() >= deadline:
                    raise TimeoutError("mock LLM stream gate was not released")
                # Whitespace reaches adapters that discard empty transport heartbeats.
                yield _delta(model, {"content": " "})
    if reply.error_after_text is not None:
        error = {"message": reply.error_after_text, "type": "server_error"}
        yield f"data: {json.dumps({'error': error})}\n\n"
        return
    for index, call in enumerate(reply.tool_calls):
        function = {"name": call.name, "arguments": ""}
        opening = {"index": index, "id": call.id, "type": "function"}
        yield _delta(model, {"tool_calls": [{**opening, "function": function}]})
    fragments = [_fragments(json.dumps(call.arguments)) for call in reply.tool_calls]
    for position in range(max((len(f) for f in fragments), default=0)):
        for index, call_fragments in enumerate(fragments):
            if position < len(call_fragments):
                function = {"arguments": call_fragments[position]}
                call_delta = {"index": index, "function": function}
                yield _delta(model, {"tool_calls": [call_delta]})
    yield _delta(model, {}, finish=_finish_reason(reply))
    if (body.get("stream_options") or {}).get("include_usage"):
        yield _chunk(model, [], usage=_usage(body, reply))
    yield "data: [DONE]\n\n"


def _completion(reply: Reply, body: dict[str, Any]) -> dict[str, Any]:
    message: dict[str, Any] = {
        "role": "assistant",
        "content": reply.text,
        "reasoning_content": reply.reasoning,
    }
    if reply.tool_calls:
        message["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                "function": {
                    "name": call.name,
                    "arguments": json.dumps(call.arguments),
                },
            }
            for call in reply.tool_calls
        ]
    return {
        "id": _COMPLETION_ID,
        "object": "chat.completion",
        "created": int(time.time()),
        "model": str(body.get("model", "")),
        "choices": [
            {"index": 0, "message": message, "finish_reason": _finish_reason(reply)}
        ],
        "usage": _usage(body, reply),
    }


def _error(message: str, status_code: int = 400) -> JSONResponse:
    return JSONResponse({"error": {"message": message}}, status_code=status_code)


def create_app() -> FastAPI:
    # Every route is async, so all state access runs on the event loop thread.
    scripts: dict[str, _Entry] = {}
    app = FastAPI(title="mock-llm-server")

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.put("/scripts/{script_id}")
    async def put_script(script_id: str, script: Script) -> Response:
        if previous := scripts.get(script_id):
            for gate in previous.gates.values():
                gate.set()
        scripts[script_id] = _Entry(script=script)
        return Response(status_code=204)

    @app.post("/scripts/{script_id}/conversations")
    async def add_conversation(script_id: str, conversation: Conversation) -> Response:
        entry = scripts.get(script_id)
        if entry is None:
            return _error(f"unknown script {script_id}", 404)
        entry.script.conversations.append(conversation)
        return Response(status_code=204)

    @app.get("/scripts/{script_id}", response_model=None)
    async def get_script(script_id: str) -> ScriptState | JSONResponse:
        entry = scripts.get(script_id)
        if entry is None:
            return _error(f"unknown script {script_id}", 404)
        return ScriptState(
            requests=list(entry.requests), pending_required=_pending_required(entry)
        )

    @app.delete("/scripts/{script_id}")
    async def delete_script(script_id: str) -> Response:
        if entry := scripts.pop(script_id, None):
            for gate in entry.gates.values():
                gate.set()
        return Response(status_code=204)

    @app.post("/scripts/{script_id}/gates/{gate_id}/release")
    async def release_gate(script_id: str, gate_id: str) -> Response:
        entry = scripts.get(script_id)
        if entry is None:
            return _error(f"unknown script {script_id}", 404)
        entry.gates.setdefault(gate_id, threading.Event()).set()
        return Response(status_code=204)

    @app.post("/scripts/{script_id}/v1/chat/completions")
    async def chat_completions(script_id: str, request: Request) -> Response:
        received_at = time.monotonic()
        body: dict[str, Any] = await request.json()
        entry: _Entry | None = scripts.get(script_id)
        if entry is None:
            return _error(f"mock_llm_server: unknown script {script_id}")
        recorded = _parse_request(body)
        recorded.received_at = received_at
        entry.requests.append(recorded)
        reply = _serve(entry, recorded)
        # Onyx retries a 400 whose message names a request parameter, so the
        # message never quotes the prompt or names a parameter.
        if reply is None and recorded.error == "no reply matched":
            return _error("mock_llm_server: no scripted reply matched this request")
        if reply is None:
            return _error("mock_llm_server: more than one scripted reply matched")
        if body.get("stream"):
            gate = (
                entry.gates.setdefault(reply.pause_after_first_chunk, threading.Event())
                if reply.pause_after_first_chunk is not None
                else None
            )
            return StreamingResponse(
                _sse(reply, body, gate, recorded), media_type="text/event-stream"
            )
        return JSONResponse(_completion(reply, body))

    @app.post("/scripts/{script_id}/v1/images/generations")
    async def image_generations(
        script_id: str,  # noqa: ARG001
        request: Request,
    ) -> Response:
        """Every script returns the same image. Image calls are not scripted."""
        body: dict[str, Any] = await request.json()
        image = {"b64_json": _IMAGE_B64, "revised_prompt": body.get("prompt", "")}
        return JSONResponse(
            {"created": int(time.time()), "data": [image] * body.get("n", 1)}
        )

    return app


@contextmanager
def run_in_thread(
    host: str = "127.0.0.1",
    port: int = 0,
    startup_timeout_s: float = 30.0,
    app: FastAPI | None = None,
) -> Iterator[str]:
    """Serve the app in a daemon thread and yield its base URL. The app is the
    mock LLM server unless another mock passes its own."""
    server = uvicorn.Server(
        uvicorn.Config(
            app or create_app(),
            host=host,
            port=port,
            log_level="warning",
            lifespan="off",
        )
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + startup_timeout_s
    while not server.started:
        if not thread.is_alive():
            raise RuntimeError("mock server exited during startup")
        if time.monotonic() > deadline:
            raise TimeoutError("mock server did not start in time")
        time.sleep(0.05)
    bound_port = server.servers[0].sockets[0].getsockname()[1]
    try:
        yield f"http://{host}:{bound_port}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)


def main() -> None:
    uvicorn.run(
        create_app(),
        host=os.environ.get("MOCK_LLM_SERVER_HOST", "0.0.0.0"),
        port=int(os.environ.get("MOCK_LLM_SERVER_PORT", "8010")),
    )


if __name__ == "__main__":
    main()
