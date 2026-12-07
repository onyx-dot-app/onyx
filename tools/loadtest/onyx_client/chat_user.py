"""Locust user that drives the Onyx chat streaming endpoint.

Each turn POSTs /api/chat/send-chat-message with stream=True and consumes the
NDJSON response line by line, firing a named pseudo-request the moment each
milestone packet arrives:

    <prefix>:first_packet         — time to first stream line
    <prefix>:first_search_doc     — time to first search-tool document batch
    <prefix>:first_answer_token   — time to first answer content (TTFT)
    <prefix>:first_dr_plan        — deep research plan started
    <prefix>:first_research_agent — first DR research agent spawned
    <prefix>:total_turn           — full turn wall time (success/failure here)

Scenario subclasses (see scenarios/) set `scenario_prefix`, `mock_model`,
`deep_research`, and timeouts. Configuration is via environment variables;
see README.md.
"""

from __future__ import annotations

import os
import time
import uuid
from typing import Any

import gevent
from locust import HttpUser, task
from locust.runners import WorkerRunner

from onyx_client import workload_metrics
from onyx_client.env import env_float, env_int
from onyx_client.messages import load_messages, sized_message
from onyx_client.pacing import pause_seconds, question_order, user_seed
from onyx_client.stream_parser import ChatStreamAnalyzer


class OnyxChatUser(HttpUser):
    abstract = True

    scenario_prefix: str = "chat"
    mock_model: str | None = None
    deep_research: bool = False

    max_session_turns: int = env_int("ONYX_SESSION_TURNS", 1)

    default_msg_chars: int = 0

    disconnect_after_milestone: str | None = None

    def wait_time(self) -> float:
        return pause_seconds(
            env_float("ONYX_WAIT_SECONDS", 15.0),
            env_float("ONYX_WAIT_JITTER", 0.5),
            self.schedule_seed,
            self.turn_index,
        )

    stream_read_timeout: float = env_float("ONYX_STREAM_READ_TIMEOUT", 180.0)

    def on_start(self) -> None:
        api_key = os.environ.get("ONYX_API_KEY")
        if not api_key:
            raise RuntimeError("ONYX_API_KEY env var is required")
        self.client.headers["Authorization"] = f"Bearer {api_key}"

        host_header = os.environ.get("ONYX_HOST_HEADER")
        if host_header:
            self.client.headers["Host"] = host_header

        provider = os.environ.get("ONYX_LLM_PROVIDER")
        model = self.mock_model or os.environ.get("ONYX_LLM_MODEL")
        self.llm_override: dict[str, Any] | None = None
        if model:
            self.llm_override = {"model_version": model}
            if provider:
                self.llm_override["model_provider"] = provider

        msg_chars = env_int("ONYX_MSG_CHARS", self.default_msg_chars)
        self.messages: list[str] = (
            [sized_message(q, msg_chars) for q in load_messages()]
            if msg_chars > 0
            else load_messages()
        )
        runner = self.environment.runner
        worker_index = runner.worker_index if isinstance(runner, WorkerRunner) else 0
        self.schedule_seed = user_seed(
            env_int("ONYX_SCHEDULE_SEED", 0),
            worker_index,
            workload_metrics.allocate_user(),
        )
        self.message_order = question_order(len(self.messages), self.schedule_seed)
        self.turn_index = 0

        self._session_id: str | None = None
        self._parent_message_id: int | None = None
        self._session_turn: int = 0

        self.file_descriptors: list[dict[str, Any]] = []
        self.setup_files()
        stagger = env_float("ONYX_START_STAGGER_SECONDS", 15.0)
        if stagger < 0:
            raise ValueError("ONYX_START_STAGGER_SECONDS must be nonnegative")
        gevent.sleep(pause_seconds(stagger / 2, 1.0, self.schedule_seed, -1))

    def setup_files(self) -> None:
        """Hook for scenarios to upload files and populate file_descriptors.
        No-op by default."""

    def _create_session(self) -> str | None:
        """Open a session for a multi-turn conversation; None on failure."""
        with self.client.post(
            "/api/chat/create-chat-session",
            json={"persona_id": 0, "description": f"loadtest-{uuid.uuid4().hex[:8]}"},
            name=f"{self.scenario_prefix}:create-session",
            catch_response=True,
        ) as response:
            if response.status_code != 200:
                response.failure(f"HTTP {response.status_code}")
                return None
            session_id = response.json().get("chat_session_id")
            if not isinstance(session_id, str) or not session_id:
                response.failure("create-chat-session: missing chat_session_id")
                return None
            response.success()
            return session_id

    def _fire(
        self,
        name: str,
        start: float,
        response_length: int = 0,
        exception: Exception | None = None,
    ) -> None:
        self.environment.events.request.fire(
            request_type="CHAT",
            name=f"{self.scenario_prefix}:{name}",
            response_time=(time.perf_counter() - start) * 1000,
            response_length=response_length,
            exception=exception,
            context={},
        )

    def _next_payload(self, message: str) -> dict[str, Any] | None:
        """Build the send payload, managing session reuse. None = skip turn
        (a multi-turn session was needed but couldn't be created)."""
        payload: dict[str, Any] = {"message": message, "stream": True}

        if self.max_session_turns > 1:
            if self._session_id is None or self._session_turn >= self.max_session_turns:
                self._session_id = self._create_session()
                self._parent_message_id = None
                self._session_turn = 0
                if self._session_id is None:
                    return None
            payload["chat_session_id"] = self._session_id
            if self._parent_message_id is not None:
                payload["parent_message_id"] = self._parent_message_id
        else:
            payload["chat_session_info"] = {
                "description": f"loadtest-{uuid.uuid4().hex[:8]}",
            }

        if self.llm_override:
            payload["llm_override"] = self.llm_override
        if self.deep_research:
            payload["deep_research"] = True
        if self.file_descriptors:
            payload["file_descriptors"] = self.file_descriptors
        return payload

    @task
    def chat_turn(self) -> None:
        counts = workload_metrics.local.setdefault(
            self.scenario_prefix, workload_metrics.Counts()
        )
        counts.active += 1
        counts.started += 1
        analyzer = ChatStreamAnalyzer()
        try:
            self._chat_turn(analyzer)
        finally:
            counts.active -= 1
            counts.finished += 1
            for name in workload_metrics.STREAM_COUNTS:
                setattr(
                    counts,
                    name,
                    getattr(counts, name) + getattr(analyzer.summary, name),
                )

    def _chat_turn(self, analyzer: ChatStreamAnalyzer) -> None:
        message = self.messages[
            self.message_order[self.turn_index % len(self.messages)]
        ]
        self.turn_index += 1

        setup_start = time.perf_counter()
        try:
            payload = self._next_payload(message)
            if payload is None:
                raise RuntimeError("Could not create chat session")
        except Exception as exc:
            self._session_id = None
            self._fire("total_turn", setup_start, exception=exc)
            return

        session_turn = (
            workload_metrics.turn_range(self._session_turn + 1)
            if self.max_session_turns > 1
            else None
        )
        start = time.perf_counter()

        def fire_turn(
            response_length: int = 0, exception: Exception | None = None
        ) -> None:
            self._fire("total_turn", start, response_length, exception)
            if session_turn is not None:
                self._fire(f"turn {session_turn}", start, response_length, exception)

        disconnect_target = self.disconnect_after_milestone
        disconnected = False
        try:
            # name= groups the auto-recorded HTTP metric; with stream=True its
            # response_time is time-to-headers only — the real signal is in
            # the CHAT milestone rows.
            with self.client.post(
                "/api/chat/send-chat-message",
                json=payload,
                stream=True,
                name=f"{self.scenario_prefix}:send (headers)",
                timeout=(30, self.stream_read_timeout),
                catch_response=True,
            ) as response:
                if response.status_code != 200:
                    response.failure(f"HTTP {response.status_code}")
                    fire_turn(
                        exception=Exception(
                            f"HTTP {response.status_code}: {response.text[:200]}"
                        )
                    )
                    self._session_id = None
                    return

                for line in response.iter_lines(decode_unicode=True):
                    for milestone in analyzer.feed(line):
                        self._fire(milestone, start)
                        if disconnect_target and milestone == disconnect_target:
                            disconnected = True
                            break
                    if disconnected:
                        break
                response.success()
        except Exception as exc:
            fire_turn(exception=exc)
            self._session_id = None
            return

        if disconnected:
            self._fire(
                "disconnected", start, response_length=analyzer.summary.answer_chars
            )
            self._session_id = None
            return

        if self.max_session_turns > 1:
            self._session_turn += 1
            rid = analyzer.summary.reserved_assistant_message_id
            if rid is not None:
                self._parent_message_id = rid

        summary = analyzer.summary
        if analyzer.completed_ok():
            fire_turn(response_length=summary.answer_chars)
        else:
            fire_turn(exception=Exception(analyzer.failure_reason()))


class BasicChatUser(OnyxChatUser):
    """Single-turn basic chat, new session each turn.

    The bulk of the default weighted mix (see README "Scenario mix").
    """

    abstract = False
    weight = 70
    mock_model = os.environ.get(
        "ONYX_CHAT_MODEL", os.environ.get("ONYX_LLM_MODEL", "mock-profile-chat-v1")
    )
