"""DaemonHarnessSandbox against a minimal backend: the shared logic reaches
the sandbox only through the hooks, and keeps its contract (session setup
once per instance, exec sessions end with their instance, purge steps run
past a failure)."""

from collections.abc import Generator
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import grpc
import pytest
from pydantic import JsonValue

from onyx.cache.interface import CacheBackend
from onyx.llm.cancellation import (
    AgentCancelled,
    CancellationSignal,
    cancellation_scope,
)
from onyx.microvm.agent_client import HostAgentError
from onyx.microvm.daemon_client import SandboxDaemonError, SandboxDaemonErrorReason
from onyx.microvm.models import (
    ExecCompletion,
    ExecEvent,
    ExecResult,
    ExecStarted,
)
from onyx.sandbox_proxy import approval_cache
from onyx.sandbox_proxy.addons.gate import parse_session_tag
from onyx.server.features.sandbox import daemon_harness
from onyx.server.features.sandbox.daemon_harness import (
    DaemonHarnessSandbox,
    RunningInstance,
)
from onyx.server.features.sandbox.firecracker import harness_state
from onyx.server.features.sandbox.firecracker.models import (
    ExecSessionRecord,
    SessionSave,
)
from onyx.server.features.sandbox.firecracker.session_saves import (
    SessionTransfer,
)
from onyx.server.features.sandbox.harness_base import (
    BrowserStream,
    ExecSessionEndedError,
    HarnessSandboxError,
)
from onyx.server.features.sandbox.models import (
    HarnessSandboxKey,
    HarnessSandboxRef,
)
from tests.unit.fakes import FakeCache


class _Backend(DaemonHarnessSandbox[RunningInstance]):
    """One instance at a time; `generation` names it. Records each hook."""

    def __init__(self, transfer: SessionTransfer | None) -> None:
        super().__init__(archive_store=None, turn_end_save_interval_seconds=0)
        self.daemon = MagicMock()
        self.daemon.health.return_value.browser_service_protocol = (
            daemon_harness.BROWSER_SERVICE_PROTOCOL
        )
        self.generation = 1
        self.running = True
        self.transfer = transfer
        self.calls: list[str] = []
        self.stop_error: Exception | None = None
        self.transfer_generations: list[int] = []

    def _egress_proxy_address(self) -> str:
        return "egress.test:8080"

    def _current(self) -> RunningInstance:
        return RunningInstance(
            daemon=self.daemon, attempt=1, generation=self.generation
        )

    def _instance(self, sandbox: HarnessSandboxKey) -> RunningInstance:  # noqa: ARG002
        self.calls.append("instance")
        return self._current()

    def _instance_if_running(
        self,
        tenant_cache: CacheBackend,  # noqa: ARG002
        sandbox_id: UUID,  # noqa: ARG002
    ) -> RunningInstance | None:
        return self._current() if self.running else None

    def _transfer(self, instance: RunningInstance) -> SessionTransfer | None:
        self.transfer_generations.append(instance.generation)
        return self.transfer

    def _mark_session_set_up(
        self,
        tenant_cache: CacheBackend,
        ref: HarnessSandboxRef,
        instance: RunningInstance,
    ) -> None:
        self.calls.append("mark")
        if instance.identity != self._current().identity:
            raise HarnessSandboxError("stopped")
        harness_state.mark_session_on_instance(
            tenant_cache, ref.sandbox_id, ref.session_id, instance.identity
        )

    def _stop(
        self,
        tenant_id: str,  # noqa: ARG002
        tenant_cache: CacheBackend,  # noqa: ARG002
        sandbox_id: UUID,  # noqa: ARG002
    ) -> None:
        self.calls.append("stop")
        if self.stop_error is not None:
            raise self.stop_error

    def _forget_sandbox(
        self,
        tenant_cache: CacheBackend,  # noqa: ARG002
        sandbox_id: UUID,  # noqa: ARG002
    ) -> None:
        self.calls.append("forget")

    def touch(self, ref: HarnessSandboxRef) -> None:  # noqa: ARG002
        self.calls.append("touch")

    def browser_call(
        self,
        ref: HarnessSandboxRef,
        method: str,
        params: dict[str, JsonValue],
        *,
        timeout_seconds: float,
        upload_paths: list[str] | None = None,
    ) -> dict[str, JsonValue]:
        raise NotImplementedError

    async def open_browser_stream(self, ref: HarnessSandboxRef) -> BrowserStream:
        raise NotImplementedError


@pytest.fixture
def cache(monkeypatch: pytest.MonkeyPatch) -> FakeCache:
    fake = FakeCache()
    monkeypatch.setattr(daemon_harness, "get_cache_backend", lambda **_: fake)
    return fake


@pytest.fixture
def ref() -> HarnessSandboxRef:
    return HarnessSandboxRef(tenant_id="tenant", sandbox_id=uuid4(), session_id=uuid4())


def test_a_session_is_restored_once_per_instance(
    cache: FakeCache, ref: HarnessSandboxRef
) -> None:
    transfer = MagicMock(spec=SessionTransfer)
    backend = _Backend(transfer)
    save = SessionSave(
        file_id="file", size_bytes=3, sha256="abc", roots=["a"], saved_at=1.0
    )
    harness_state.set_session_save(cache, ref.session_id, save)

    backend.stat_files(ref, ["a"])
    backend.stat_files(ref, ["a"])
    transfer.restore.assert_called_once_with(
        session_id=ref.session_id, save=save, browser_profile=False
    )
    assert backend.calls.count("mark") == 1

    backend.generation = 2
    backend.stat_files(ref, ["a"])
    assert transfer.restore.call_count == 2
    assert harness_state.sessions_on_instance(cache, ref.sandbox_id, (1, 2)) == [
        ref.session_id
    ]


def test_the_browser_profile_is_restored_private_to_the_browser(
    cache: FakeCache, ref: HarnessSandboxRef
) -> None:
    """The daemon makes the profile session private before it extracts, so
    no command opens a restored profile file before the browser takes it."""
    transfer = MagicMock(spec=SessionTransfer)
    backend = _Backend(transfer)
    save = SessionSave(
        file_id="file", size_bytes=3, sha256="abc", roots=["chrome"], saved_at=1.0
    )
    harness_state.set_session_save(cache, ref.sandbox_id, save)
    backend.daemon.browser_start.return_value = daemon_harness.BROWSER_SERVICE_PROTOCOL
    backend._browser_instance(ref)
    transfer.restore.assert_called_once_with(
        session_id=ref.sandbox_id, save=save, browser_profile=True
    )


@pytest.mark.parametrize(
    ("protocol", "refusal"),
    [
        (0, "older image"),
        (daemon_harness.BROWSER_SERVICE_PROTOCOL - 1, "older image"),
        (daemon_harness.BROWSER_SERVICE_PROTOCOL + 1, "newer browser"),
    ],
)
def test_an_older_daemon_gets_no_profile_and_no_browser(
    cache: FakeCache, ref: HarnessSandboxRef, protocol: int, refusal: str
) -> None:
    """The protocol check comes before the profile restore and the start: an
    older image must not start Chrome with the saved sign-ins."""
    transfer = MagicMock(spec=SessionTransfer)
    backend = _Backend(transfer)
    save = SessionSave(
        file_id="file", size_bytes=3, sha256="abc", roots=["chrome"], saved_at=1.0
    )
    harness_state.set_session_save(cache, ref.sandbox_id, save)
    backend.daemon.health.return_value.browser_service_protocol = protocol
    backend.daemon.browser_start.return_value = protocol
    with pytest.raises(HarnessSandboxError, match=refusal):
        backend._browser_instance(ref)
    for call in transfer.restore.call_args_list:
        assert call.kwargs["browser_profile"] is False
    backend.daemon.browser_start.assert_not_called()


def test_the_profile_is_restored_only_on_the_instance_that_was_checked(
    cache: FakeCache, ref: HarnessSandboxRef
) -> None:
    """A placement that changes after the protocol check can find an older
    image. The profile restore goes to the checked instance, never to the
    new one, and the call fails without a browser start."""
    transfer = MagicMock(spec=SessionTransfer)
    backend = _Backend(transfer)
    save = SessionSave(
        file_id="file", size_bytes=3, sha256="abc", roots=["chrome"], saved_at=1.0
    )
    harness_state.set_session_save(cache, ref.sandbox_id, save)
    older = MagicMock()
    older.health.return_value.browser_service_protocol = 0
    checked = backend.daemon

    def replaced_after_the_check() -> None:
        backend.generation = 2
        backend.daemon = older

    checked.health.side_effect = lambda: (
        replaced_after_the_check(),
        MagicMock(browser_service_protocol=daemon_harness.BROWSER_SERVICE_PROTOCOL),
    )[1]
    with pytest.raises(HarnessSandboxError):
        backend._browser_instance(ref)
    assert 2 not in backend.transfer_generations
    checked.browser_start.assert_not_called()
    older.browser_start.assert_not_called()


def test_without_a_transfer_a_session_is_set_up_without_a_restore(
    cache: FakeCache, ref: HarnessSandboxRef
) -> None:
    backend = _Backend(None)
    backend.stat_files(ref, ["a"])
    assert backend.calls == ["instance", "mark"]
    assert harness_state.sessions_on_instance(cache, ref.sandbox_id, (1, 1)) == [
        ref.session_id
    ]


def test_a_resumed_view_finds_a_browser_only_where_it_started_for_the_chat(
    monkeypatch: pytest.MonkeyPatch,
    cache: FakeCache,  # noqa: ARG001
    ref: HarnessSandboxRef,
) -> None:
    """A resumed live view checks this without starting anything."""
    backend = _Backend(None)
    backend.daemon.browser_start.return_value = daemon_harness.BROWSER_SERVICE_PROTOCOL
    assert not backend.browser_running(ref)
    backend._browser_instance(ref)
    assert backend.browser_running(ref)
    other_chat = ref.model_copy(update={"session_id": uuid4()})
    assert not backend.browser_running(other_chat)
    # A new instance has not started the browser
    backend.generation = 2
    assert not backend.browser_running(ref)
    backend.generation = 1
    # Clearing the browser data stops Chrome
    monkeypatch.setattr(daemon_harness, "delete_session_archives", MagicMock())
    backend.clear_browser_data(ref)
    assert not backend.browser_running(ref)
    backend._browser_instance(ref)
    backend.running = False
    assert not backend.browser_running(ref)


_OLDER = "This sandbox runs an older image without this browser"


@pytest.mark.parametrize(
    ("protocol", "message"),
    [
        # Protocol 2 has no `site` method, which the site approval needs.
        # With no session saves, no idle stop restarts the sandbox.
        (2, f"{_OLDER}. Session saves are off on this Onyx server, so the sandbox"),
        # A backend rolled back behind its runtime.
        (
            daemon_harness.BROWSER_SERVICE_PROTOCOL + 1,
            daemon_harness._NEWER_BROWSER_IMAGE,
        ),
    ],
)
def test_a_browser_on_another_protocol_does_not_start(
    cache: FakeCache,  # noqa: ARG001
    ref: HarnessSandboxRef,
    protocol: int,
    message: str,
) -> None:
    backend = _Backend(None)
    backend.daemon.browser_start.return_value = protocol
    with pytest.raises(HarnessSandboxError) as raised:
        backend._browser_instance(ref)
    assert str(raised.value).startswith(message)


def test_an_older_image_with_session_saves_updates_at_a_restart(
    cache: FakeCache,  # noqa: ARG001
    ref: HarnessSandboxRef,
) -> None:
    backend = _Backend(None)
    backend._archives = MagicMock()
    backend.daemon.browser_start.return_value = 2
    with pytest.raises(HarnessSandboxError) as raised:
        backend._browser_instance(ref)
    assert str(raised.value) == f"{_OLDER}; it updates after the sandbox restarts."


def test_an_exec_session_ends_with_its_instance(
    cache: FakeCache, ref: HarnessSandboxRef
) -> None:
    backend = _Backend(None)
    record = ExecSessionRecord(
        exec_session_id="s1",
        chat_session_id=str(ref.session_id),
        execution_id="e1",
        attempt=1,
        generation=1,
        last_used=1.0,
    )
    harness_state.put_exec_session(cache, ref.sandbox_id, record)
    backend.generation = 2

    with pytest.raises(ExecSessionEndedError):
        list(backend.write_stdin(ref, "s1"))
    assert harness_state.get_exec_session(cache, ref.sandbox_id, "s1") is None
    backend.daemon.interact.assert_not_called()


def test_a_session_purge_cancels_only_its_commands_on_the_running_instance(
    cache: FakeCache, ref: HarnessSandboxRef
) -> None:
    backend = _Backend(None)
    other = uuid4()
    for exec_id, session, generation in (
        ("mine", ref.session_id, 1),
        ("old", ref.session_id, 0),
        ("other", other, 1),
    ):
        harness_state.put_exec_session(
            cache,
            ref.sandbox_id,
            ExecSessionRecord(
                exec_session_id=exec_id,
                chat_session_id=str(session),
                execution_id=f"e-{exec_id}",
                attempt=1,
                generation=generation,
                last_used=1.0,
            ),
        )

    backend.purge_session(
        tenant_id=ref.tenant_id, sandbox_id=ref.sandbox_id, session_id=ref.session_id
    )

    backend.daemon.cancel.assert_called_once_with("e-mine")
    assert harness_state.get_exec_session(cache, ref.sandbox_id, "mine") is None
    assert harness_state.get_exec_session(cache, ref.sandbox_id, "old") is None
    assert harness_state.get_exec_session(cache, ref.sandbox_id, "other") is not None
    assert harness_state.is_purged(cache, ref.sandbox_id, ref.session_id)
    # The sandbox is never started for a purge.
    assert "instance" not in backend.calls


def test_a_sandbox_purge_forgets_the_sandbox_when_its_stop_fails(
    cache: FakeCache, ref: HarnessSandboxRef
) -> None:
    backend = _Backend(None)
    backend.stop_error = RuntimeError("agent down")
    harness_state.mark_session_on_instance(
        cache, ref.sandbox_id, ref.session_id, (1, 1)
    )

    with pytest.raises(RuntimeError, match="agent down"):
        backend.purge_sandbox(tenant_id=ref.tenant_id, sandbox_id=ref.sandbox_id)

    assert backend.calls == ["stop", "forget"]
    assert harness_state.sessions_on_instance(cache, ref.sandbox_id, (1, 1)) == []


def test_a_command_uses_the_backends_egress_proxy(
    cache: FakeCache,
    ref: HarnessSandboxRef,
) -> None:
    backend = _Backend(None)
    backend.daemon.start.side_effect = RuntimeError("started")

    with pytest.raises(RuntimeError, match="started"):
        list(backend.exec_command(ref, "true"))

    env = backend.daemon.start.call_args.args[0].env
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        assert env[name].startswith(f"http://{ref.session_id}.")
        assert env[name].endswith(":x@egress.test:8080")
    tag = env["HTTP_PROXY"].removeprefix("http://").split(":")[0]
    session_id, command_id, secret = parse_session_tag(tag)
    assert session_id == ref.session_id
    assert approval_cache.command_is_registered(command_id, session_id, secret, cache)


def _broken_stream(
    code: grpc.StatusCode = grpc.StatusCode.UNAVAILABLE,
) -> HostAgentError:
    return HostAgentError(code, "stream broke", None)


def _run_hook(backend: _Backend, ref: HarnessSandboxRef) -> object:
    return backend.run_hook_command(
        ref,
        "cat",
        stdin=b"{}",
        env={},
        timeout_seconds=5.0,
        max_output_bytes=1024,
    )


def test_a_hook_whose_start_never_arrives_is_found_and_canceled(
    cache: FakeCache,  # noqa: ARG001
    ref: HarnessSandboxRef,
) -> None:
    """The command can start before the stream breaks and its ExecStarted is
    lost: the hook's start label finds it."""
    backend = _Backend(None)

    def run(_: object) -> Generator[ExecEvent]:
        raise _broken_stream()
        yield  # noqa: B901

    backend.daemon.run.side_effect = run
    backend.daemon.list_executions.return_value = [MagicMock(execution_id="lost")]

    with pytest.raises(HostAgentError):
        _run_hook(backend, ref)

    command = backend.daemon.run.call_args.args[0]
    backend.daemon.list_executions.assert_called_once_with(command.labels)
    assert command.labels
    backend.daemon.cancel.assert_called_once_with("lost")


def test_a_stop_that_breaks_the_hook_stream_cancels_the_turn(
    cache: FakeCache,  # noqa: ARG001
    ref: HarnessSandboxRef,
) -> None:
    backend = _Backend(None)
    signal = CancellationSignal()

    def run(_: object) -> Generator[ExecEvent]:
        yield ExecStarted(execution_id="e1", pid=1, started_at=None, deadline_at=None)
        signal.cancel("user")
        raise _broken_stream(grpc.StatusCode.CANCELLED)

    backend.daemon.run.side_effect = run
    backend.daemon.interact.return_value = 2

    with cancellation_scope(signal), pytest.raises(AgentCancelled):
        _run_hook(backend, ref)
    backend.daemon.cancel.assert_called_with("e1")


def test_a_hook_whose_stdin_write_fails_is_canceled(
    cache: FakeCache,  # noqa: ARG001
    ref: HarnessSandboxRef,
) -> None:
    """The hook may have read part of its input and could act on it, so the
    run fails, which honors the hook's onFailure, and the command is
    canceled rather than left to wait for its deadline."""
    backend = _Backend(None)

    def run(_: object) -> Generator[ExecEvent]:
        yield ExecStarted(execution_id="e1", pid=1, started_at=None, deadline_at=None)
        yield ExecResult(
            completion=ExecCompletion.EXITED,
            exit_code=0,
            signal=0,
            finished_at=None,
            stdout_bytes=0,
            stderr_bytes=0,
        )

    backend.daemon.run.side_effect = run
    timeout = SandboxDaemonError(
        grpc.StatusCode.INTERNAL, "i/o timeout", SandboxDaemonErrorReason.INTERNAL
    )
    backend.daemon.interact.side_effect = [timeout, 0]

    with pytest.raises(SandboxDaemonError):
        _run_hook(backend, ref)

    backend.daemon.cancel.assert_called_once_with("e1")
