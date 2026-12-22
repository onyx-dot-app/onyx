"""The browser of FirecrackerHarnessSandbox against Redis, a fake host agent
and a fake browser service (a TCP server in the service's framing behind the
fake agent's Dial): agent calls, the live view stream, the profile save on a
stop, and "clear browser data"."""

import asyncio
import io
import socket
import socketserver
import threading
import time
import zipfile
from collections.abc import Generator
from uuid import UUID, uuid4

import grpc
import pytest
from pydantic import JsonValue

from onyx.cache.factory import get_cache_backend, get_shared_cache_backend
from onyx.cache.interface import CacheBackend, CacheLock
from onyx.llm.cancellation import (
    AgentCancelled,
    CancellationSignal,
    cancellation_scope,
)
from onyx.microvm import registry
from onyx.microvm.browser_protocol import (
    BROWSER_SERVICE_PORT,
    MAX_FRAME_BYTES,
    BrowserFrame,
    BrowserFramingError,
    FrameDecoder,
    FrameKind,
    encode_frame,
    json_frame,
    parse_json_frame,
    view_hello,
)
from onyx.microvm.daemon_client import (
    SandboxDaemonClient,
    SandboxDaemonError,
    SandboxDaemonErrorReason,
)
from onyx.microvm.lifecycle import (
    NoCheckpointSupport,
    VmStopOutcome,
    evict_idle_sandbox_vm,
)
from onyx.microvm.registry import get_sandbox_placement
from onyx.server.features.sandbox import daemon_harness
from onyx.server.features.sandbox.firecracker import (
    harness_sandbox as harness_sandbox_module,
)
from onyx.server.features.sandbox.firecracker import harness_state
from onyx.server.features.sandbox.firecracker.harness_sandbox import (
    FirecrackerHarnessSandbox,
    PlacedInstance,
)
from onyx.server.features.sandbox.firecracker.session_saves import (
    session_save_lock,
)
from onyx.server.features.sandbox.harness_base import HarnessSandboxError
from onyx.server.features.sandbox.models import HarnessSandboxRef
from tests.external_dependency_unit.microvm.conftest import (
    TENANT_ID,
    AddNode,
    NewSandboxId,
)
from tests.external_dependency_unit.microvm.fake_agent import (
    InsecureClientFactory,
    RunningFakeAgent,
)
from tests.external_dependency_unit.microvm.test_firecracker_session_saves import (
    FakeArchiveStore,
)

JPEG = b"\xff\xd8\xff\xe0frame\xff\xd9"


class FakeBrowserService:
    """The guest's browser service: answers an agent call with `answer` (or
    sends `raw_answer`), and streams a view: a tabs message and a JPEG
    frame, then an echo of each viewer message."""

    def __init__(self) -> None:
        self.hellos: list[dict[str, JsonValue]] = []
        self.viewer_messages: list[dict[str, JsonValue]] = []
        self.answer: dict[str, JsonValue] = {"ok": True, "result": {"tab": "t1"}}
        self.raw_answer: bytes | None = None
        # A call waits for this before it answers.
        self.release = threading.Event()
        self.release.set()
        self.called = threading.Event()
        self.closed_views = threading.Event()
        self._connections: list[socket.socket] = []
        service = self

        class Handler(socketserver.BaseRequestHandler):
            def handle(self) -> None:
                service._serve(self.request)

        self.server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def address(self) -> tuple[str, int]:
        host, port = self.server.server_address[:2]
        return str(host), int(port)

    def stop(self) -> None:
        self.release.set()
        self.server.shutdown()
        self.server.server_close()
        for conn in self._connections:
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def _serve(self, conn: socket.socket) -> None:
        self._connections.append(conn)
        decoder = FrameDecoder()
        frames: list[BrowserFrame] = []
        while not frames:
            data = conn.recv(65536)
            if not data:
                return
            frames = decoder.feed(data)
        hello = parse_json_frame(frames.pop(0))
        self.hellos.append(hello)
        if hello["op"] == "call":
            self.called.set()
            self.release.wait(10)
            conn.sendall(
                self.raw_answer
                if self.raw_answer is not None
                else encode_frame(json_frame(self.answer))
            )
            return
        conn.sendall(encode_frame(json_frame({"type": "tabs", "tabs": []})))
        conn.sendall(encode_frame(BrowserFrame(kind=FrameKind.JPEG, payload=JPEG)))
        try:
            while True:
                for frame in frames:
                    message = parse_json_frame(frame)
                    self.viewer_messages.append(message)
                    conn.sendall(
                        encode_frame(json_frame({"type": "echo", "message": message}))
                    )
                data = conn.recv(65536)
                if not data:
                    return
                frames = decoder.feed(data)
        except OSError:
            return
        finally:
            self.closed_views.set()


@pytest.fixture
def node(add_node: AddNode) -> RunningFakeAgent:
    return add_node(f"fcb-{uuid4().hex[:6]}")


@pytest.fixture
def store(node: RunningFakeAgent) -> FakeArchiveStore:
    return FakeArchiveStore(node)


@pytest.fixture
def sandbox(
    client_factory: InsecureClientFactory, store: FakeArchiveStore
) -> FirecrackerHarnessSandbox:
    return FirecrackerHarnessSandbox(
        template="tpl-1",
        client_factory=client_factory,
        archive_store=store,
        turn_end_save_interval_seconds=0,
    )


@pytest.fixture
def ref(
    tenant_cache: CacheBackend, new_sandbox_id: NewSandboxId
) -> Generator[HarnessSandboxRef, None, None]:
    ref = HarnessSandboxRef(
        tenant_id=TENANT_ID, sandbox_id=new_sandbox_id(), session_id=uuid4()
    )
    yield ref
    for prefix in (
        harness_state.EXEC_SESSIONS_PREFIX,
        harness_state.ACTIVITY_PREFIX,
        harness_state.SESSION_INSTANCES_PREFIX,
        harness_state.LAST_ATTEMPT_PREFIX,
        harness_state.SAVED_SESSIONS_PREFIX,
        harness_state.WANTED_PREFIX,
        harness_state.PURGED_SANDBOX_PREFIX,
    ):
        tenant_cache.delete(prefix + str(ref.sandbox_id))
    for session_id in (ref.session_id, ref.sandbox_id):
        for prefix in (
            harness_state.SESSION_SAVE_PREFIX,
            harness_state.PURGED_SESSION_PREFIX,
        ):
            tenant_cache.delete(prefix + str(session_id))


@pytest.fixture
def service(
    node: RunningFakeAgent, ref: HarnessSandboxRef
) -> Generator[FakeBrowserService, None, None]:
    service = FakeBrowserService()
    node.agent.dial_targets[(str(ref.sandbox_id), BROWSER_SERVICE_PORT)] = (
        service.address
    )
    yield service
    service.stop()


def _sleep(sandbox: FirecrackerHarnessSandbox, ref: HarnessSandboxRef) -> VmStopOutcome:
    """The idle stop of the sandbox now, as if it were idle long enough."""
    tenant_cache = get_cache_backend(tenant_id=TENANT_ID)
    tenant_cache.delete(harness_state.WANTED_PREFIX + str(ref.sandbox_id))
    return evict_idle_sandbox_vm(
        get_shared_cache_backend(),
        tenant_cache,
        sandbox._client_factory,
        sandbox.session_checkpointer() or NoCheckpointSupport(),
        sandbox,
        tenant_id=TENANT_ID,
        sandbox_id=ref.sandbox_id,
        last_active=0,
        now=int(time.time()),
    )


def _saved_profile(
    tenant_cache: CacheBackend,
    sandbox: FirecrackerHarnessSandbox,
    node: RunningFakeAgent,
    ref: HarnessSandboxRef,
) -> str:
    """Start the browser, give its profile a cookie and stop the VM; returns
    the file ID of the profile's save."""
    sid = str(ref.sandbox_id)
    sandbox.browser_call(ref, "status", {}, timeout_seconds=10)
    node.agent.files[(sid, sid, "chrome/Default/Cookies")] = b"x"
    assert _sleep(sandbox, ref) is VmStopOutcome.STOPPED
    save = harness_state.get_session_save(tenant_cache, ref.sandbox_id)
    assert save is not None and save.file_id is not None
    return save.file_id


def test_frame_decoder_splits_a_stream_and_rejects_bad_lengths() -> None:
    first = json_frame({"op": "view"})
    second = BrowserFrame(kind=FrameKind.JPEG, payload=JPEG)
    data = encode_frame(first) + encode_frame(second)
    decoder = FrameDecoder()
    frames = [frame for byte in data for frame in decoder.feed(bytes([byte]))]
    assert frames == [first, second]
    assert decoder.pending_bytes == 0

    with pytest.raises(BrowserFramingError):
        FrameDecoder().feed((MAX_FRAME_BYTES + 1).to_bytes(4, "big") + b"\x01")
    with pytest.raises(BrowserFramingError):
        FrameDecoder().feed(b"\x00\x00\x00\x00")
    with pytest.raises(BrowserFramingError):
        FrameDecoder().feed(b"\x00\x00\x00\x02\x07x")
    with pytest.raises(BrowserFramingError):
        parse_json_frame(BrowserFrame(kind=FrameKind.JSON, payload=b"[1]"))


def test_a_call_restores_the_profile_starts_the_browser_and_returns_the_result(
    tenant_cache: CacheBackend,
    sandbox: FirecrackerHarnessSandbox,
    node: RunningFakeAgent,
    service: FakeBrowserService,
    ref: HarnessSandboxRef,
) -> None:
    result = sandbox.browser_call(
        ref, "open", {"url": "example.com"}, timeout_seconds=10
    )

    assert result == {"tab": "t1"}
    assert service.hellos == [
        {
            "op": "call",
            "chat": str(ref.session_id),
            "method": "open",
            "params": {"url": "example.com"},
        }
    ]
    assert node.agent.events == [f"browser_start:{ref.sandbox_id}"]
    # The daemon makes the chat's folder, where the browser saves downloads.
    assert node.agent.browser_chats == [str(ref.session_id)]
    placement = harness_state.sessions_on_instance(
        tenant_cache,
        ref.sandbox_id,
        next(
            (vm.attempt, vm.generation)
            for vm in node.agent.vms.values()
            if vm.sandbox_id == str(ref.sandbox_id)
        ),
    )
    # The profile session is set up on the instance, so a stop saves it.
    assert ref.sandbox_id in placement


def test_the_next_vm_restores_the_profile_private_to_the_browser(
    tenant_cache: CacheBackend,
    sandbox: FirecrackerHarnessSandbox,
    node: RunningFakeAgent,
    service: FakeBrowserService,  # noqa: ARG001
    ref: HarnessSandboxRef,
) -> None:
    """Only the profile restore asks the daemon to keep the session private
    to the browser user from the time it appears."""
    _saved_profile(tenant_cache, sandbox, node, ref)
    node.agent.restores.clear()
    sandbox.browser_call(ref, "status", {}, timeout_seconds=10)
    assert (str(ref.sandbox_id), True) in node.agent.restores
    assert all(
        not profile
        for session, profile in node.agent.restores
        if session != str(ref.sandbox_id)
    )


def test_an_upload_is_staged_by_the_daemon_for_the_browser(
    sandbox: FirecrackerHarnessSandbox,
    node: RunningFakeAgent,
    service: FakeBrowserService,  # noqa: ARG001
    ref: HarnessSandboxRef,
) -> None:
    sandbox.write_file(ref, "report.pdf", b"%PDF")
    staged = sandbox.browser_stage_upload(ref, ["report.pdf"], timeout_seconds=10)
    assert staged == ["/run/onyx-browser/uploads/s/0/report.pdf"]
    assert node.agent.staged_uploads == [(str(ref.session_id), ["report.pdf"])]
    with pytest.raises(HarnessSandboxError, match="cannot go to the browser"):
        sandbox.browser_stage_upload(ref, ["missing.pdf"], timeout_seconds=10)


def test_an_upload_call_stages_on_the_instance_that_serves_it(
    sandbox: FirecrackerHarnessSandbox,
    node: RunningFakeAgent,
    service: FakeBrowserService,
    ref: HarnessSandboxRef,
) -> None:
    """A staged copy is only on the VM instance that made it, so the call
    stages its files itself, on the instance that it dials."""
    sandbox.write_file(ref, "report.pdf", b"%PDF")
    sandbox.browser_call(
        ref,
        "act",
        {"action": "upload", "paths": ["report.pdf"]},
        timeout_seconds=10,
        upload_paths=["report.pdf"],
    )
    assert node.agent.staged_uploads == [(str(ref.session_id), ["report.pdf"])]
    assert service.hellos[-1]["params"] == {
        "action": "upload",
        "paths": ["/run/onyx-browser/uploads/s/0/report.pdf"],
    }


def test_the_staging_and_the_browser_share_the_call_budget(
    sandbox: FirecrackerHarnessSandbox,
    node: RunningFakeAgent,
    service: FakeBrowserService,
    ref: HarnessSandboxRef,
) -> None:
    """The dial gets only what the staging left of timeout_seconds: a
    browser that does not answer fails the call at the budget, not at the
    budget plus the staging time."""
    sandbox.write_file(ref, "report.pdf", b"%PDF")
    sandbox.browser_call(ref, "status", {}, timeout_seconds=10)
    node.agent.stage_upload_seconds = 2.0
    service.release.clear()
    started = time.monotonic()
    try:
        with pytest.raises(HarnessSandboxError, match="did not answer within 3"):
            sandbox.browser_call(
                ref,
                "act",
                {"action": "upload", "paths": ["report.pdf"]},
                timeout_seconds=3,
                upload_paths=["report.pdf"],
            )
    finally:
        service.release.set()
    assert time.monotonic() - started < 4


def test_a_stop_cancels_a_call_while_its_files_are_staged(
    sandbox: FirecrackerHarnessSandbox,
    node: RunningFakeAgent,
    service: FakeBrowserService,
    ref: HarnessSandboxRef,
) -> None:
    sandbox.write_file(ref, "report.pdf", b"%PDF")
    sandbox.browser_call(ref, "status", {}, timeout_seconds=10)
    hellos = len(service.hellos)
    node.agent.stage_upload_seconds = 20.0
    signal = CancellationSignal()

    def cancel_once_staging() -> None:
        if node.agent.stage_upload_started.wait(10):
            signal.cancel()

    threading.Thread(target=cancel_once_staging, daemon=True).start()
    started = time.monotonic()
    try:
        with cancellation_scope(signal), pytest.raises(AgentCancelled):
            sandbox.browser_call(
                ref,
                "act",
                {"action": "upload", "paths": ["report.pdf"]},
                timeout_seconds=30,
                upload_paths=["report.pdf"],
            )
    finally:
        node.agent.stage_upload_release.set()
    assert time.monotonic() - started < 10
    assert len(service.hellos) == hellos


def test_a_call_fails_when_the_vm_instance_changes_during_setup(
    monkeypatch: pytest.MonkeyPatch,
    sandbox: FirecrackerHarnessSandbox,
    node: RunningFakeAgent,
    service: FakeBrowserService,
    ref: HarnessSandboxRef,
) -> None:
    """The profile is set up on the instance whose browser protocol was
    checked, and the call fails when placement moved to another instance
    meanwhile: no browser starts."""
    set_up_session = sandbox._set_up_session

    def placement_moves_for_the_profile(
        instance: PlacedInstance, r: HarnessSandboxRef
    ) -> tuple[PlacedInstance, SandboxDaemonClient]:
        if r.session_id == ref.sandbox_id:
            moved = get_sandbox_placement(
                get_cache_backend(tenant_id=TENANT_ID), ref.sandbox_id
            )
            assert moved is not None
            monkeypatch.setattr(
                harness_sandbox_module,
                "get_sandbox_placement",
                lambda *_: moved.model_copy(
                    update={"generation": moved.generation + 1}
                ),
            )
        return set_up_session(instance, r)

    monkeypatch.setattr(sandbox, "_set_up_session", placement_moves_for_the_profile)

    with pytest.raises(HarnessSandboxError, match="stopped"):
        sandbox.browser_call(ref, "status", {}, timeout_seconds=10)
    assert node.agent.events == []
    assert service.hellos == []


def test_a_refused_call_raises_the_service_message(
    sandbox: FirecrackerHarnessSandbox,
    service: FakeBrowserService,
    ref: HarnessSandboxRef,
) -> None:
    message = (
        "A human controls this tab. Open a new tab with "
        "browser_open(new_tab=true) to keep working, or ask the user to "
        "release control."
    )
    service.answer = {
        "ok": False,
        "error": {"code": "human_control", "message": message},
    }

    with pytest.raises(HarnessSandboxError) as raised:
        sandbox.browser_call(ref, "act", {"action": "click"}, timeout_seconds=10)
    assert str(raised.value) == message


def test_bad_answers_and_an_unreachable_browser_raise_sandbox_errors(
    sandbox: FirecrackerHarnessSandbox,
    node: RunningFakeAgent,
    service: FakeBrowserService,
    ref: HarnessSandboxRef,
) -> None:
    service.raw_answer = (MAX_FRAME_BYTES + 1).to_bytes(4, "big")
    with pytest.raises(HarnessSandboxError, match="bad answer"):
        sandbox.browser_call(ref, "status", {}, timeout_seconds=10)

    service.raw_answer = b""
    with pytest.raises(HarnessSandboxError, match="without an answer"):
        sandbox.browser_call(ref, "status", {}, timeout_seconds=10)

    service.release.clear()
    service.raw_answer = None
    with pytest.raises(HarnessSandboxError, match="did not answer within 1"):
        sandbox.browser_call(ref, "status", {}, timeout_seconds=1)
    service.release.set()

    del node.agent.dial_targets[(str(ref.sandbox_id), BROWSER_SERVICE_PORT)]
    with pytest.raises(HarnessSandboxError, match="Could not reach the browser"):
        sandbox.browser_call(ref, "status", {}, timeout_seconds=10)

    node.agent.browser_start_error = grpc.StatusCode.UNIMPLEMENTED
    with pytest.raises(HarnessSandboxError, match="older image"):
        sandbox.browser_call(ref, "status", {}, timeout_seconds=10)

    node.agent.browser_start_error = None
    node.agent.browser_service_protocol = 0
    with pytest.raises(HarnessSandboxError, match="older image"):
        sandbox.browser_call(ref, "status", {}, timeout_seconds=10)

    # An image from before screenshots came back as data.
    node.agent.browser_service_protocol = 1
    with pytest.raises(HarnessSandboxError, match="older image"):
        sandbox.browser_call(ref, "status", {}, timeout_seconds=10)


def test_a_stop_cancels_a_call_in_progress(
    sandbox: FirecrackerHarnessSandbox,
    service: FakeBrowserService,
    ref: HarnessSandboxRef,
) -> None:
    service.release.clear()
    signal = CancellationSignal()

    def cancel_once_called() -> None:
        # Cancel only while the reply wait blocks, not during VM setup.
        if service.called.wait(10):
            signal.cancel()

    threading.Thread(target=cancel_once_called, daemon=True).start()
    started = time.monotonic()
    try:
        with cancellation_scope(signal), pytest.raises(AgentCancelled):
            sandbox.browser_call(ref, "status", {}, timeout_seconds=30)
    finally:
        service.release.set()
    assert time.monotonic() - started < 10


def test_the_live_view_streams_frames_both_ways(
    sandbox: FirecrackerHarnessSandbox,
    service: FakeBrowserService,
    ref: HarnessSandboxRef,
) -> None:
    async def view() -> list[BrowserFrame]:
        stream = await sandbox.open_browser_stream(ref)
        try:
            await stream.send(view_hello(str(ref.session_id)))
            await stream.send(json_frame({"type": "takeControl"}))
            frames = []
            for _ in range(3):
                frame = await stream.receive()
                assert frame is not None
                frames.append(frame)
            return frames
        finally:
            await stream.aclose()

    frames = asyncio.run(view())

    assert [frame.kind for frame in frames] == [
        FrameKind.JSON,
        FrameKind.JPEG,
        FrameKind.JSON,
    ]
    assert frames[1].payload == JPEG
    assert parse_json_frame(frames[2]) == {
        "type": "echo",
        "message": {"type": "takeControl"},
    }
    assert service.hellos[0]["op"] == "view"
    assert service.hellos[0]["chat"] == str(ref.session_id)
    assert service.closed_views.wait(10)


def test_an_open_live_view_keeps_the_vm(
    sandbox: FirecrackerHarnessSandbox,
    service: FakeBrowserService,  # noqa: ARG001
    ref: HarnessSandboxRef,
) -> None:
    sandbox.browser_call(ref, "status", {}, timeout_seconds=10)
    sandbox.renew_browser_view(ref)
    assert sandbox.is_busy(tenant_id=TENANT_ID, sandbox_id=ref.sandbox_id)
    assert _sleep(sandbox, ref) is VmStopOutcome.KEPT_BUSY


def test_a_stop_closes_chrome_before_it_saves_the_profile_without_caches(
    tenant_cache: CacheBackend,
    sandbox: FirecrackerHarnessSandbox,
    node: RunningFakeAgent,
    store: FakeArchiveStore,
    service: FakeBrowserService,  # noqa: ARG001
    ref: HarnessSandboxRef,
) -> None:
    sandbox.browser_call(ref, "status", {}, timeout_seconds=10)
    sid = profile = str(ref.sandbox_id)
    for path in (
        "chrome/Default/Cookies",
        "chrome/Default/Cache/Cache_Data/data_0",
        "chrome/Default/Code Cache/js/index",
        "chrome/Default/Service Worker/CacheStorage/abc/index",
        "chrome/Default/Service Worker/Database/MANIFEST",
        "chrome/GrShaderCache/data_1",
        "chrome/Crashpad/settings.dat",
        "chrome/SingletonLock",
    ):
        node.agent.files[(sid, profile, path)] = b"x"

    assert _sleep(sandbox, ref) is VmStopOutcome.STOPPED

    events = node.agent.events
    assert events.index("browser_stop") < events.index(f"capture:{profile}")
    save = harness_state.get_session_save(tenant_cache, ref.sandbox_id)
    assert save is not None and save.file_id is not None
    with zipfile.ZipFile(io.BytesIO(node.agent.objects[save.file_id])) as archive:
        assert sorted(archive.namelist()) == [
            "chrome/Default/Cookies",
            "chrome/Default/Service Worker/Database/MANIFEST",
        ]

    # The next VM gets the profile back before the browser starts.
    sandbox.browser_call(ref, "status", {}, timeout_seconds=10)
    assert node.agent.files[(sid, profile, "chrome/Default/Cookies")] == b"x"
    assert store.downloads == 1


def test_a_stop_that_a_call_cancels_starts_chrome_again(
    sandbox: FirecrackerHarnessSandbox,
    node: RunningFakeAgent,
    service: FakeBrowserService,  # noqa: ARG001
    ref: HarnessSandboxRef,
) -> None:
    """The VM stays, so its browser runs again as before the stop."""
    sandbox.browser_call(ref, "status", {}, timeout_seconds=10)
    sandbox.write_file(ref, "notes.txt", b"a")
    node.agent.capture_delay_seconds = 30.0
    outcome: list[VmStopOutcome] = []
    stop = threading.Thread(target=lambda: outcome.append(_sleep(sandbox, ref)))
    stop.start()
    try:
        assert node.agent.capture_started.wait(timeout=10)
        assert sandbox.read_file(ref, "notes.txt", max_bytes=10) == b"a"
    finally:
        # A wanted sandbox cancels the delayed capture, so the stop ends.
        harness_state.note_wanted(
            get_cache_backend(tenant_id=TENANT_ID), ref.sandbox_id
        )
        stop.join(timeout=40)
    assert not stop.is_alive()

    assert outcome == [VmStopOutcome.KEPT_NO_CHECKPOINT]
    events = node.agent.events
    assert f"browser_start:{ref.sandbox_id}" in events[events.index("browser_stop") :]


def test_a_browser_call_sets_up_the_chat_session_so_its_downloads_are_saved(
    tenant_cache: CacheBackend,
    sandbox: FirecrackerHarnessSandbox,
    node: RunningFakeAgent,
    store: FakeArchiveStore,
    service: FakeBrowserService,  # noqa: ARG001
    ref: HarnessSandboxRef,
) -> None:
    """A browser call before any sandbox tool: the chat's downloads still
    get saved at the stop and come back on the next VM."""
    sandbox.browser_call(ref, "status", {}, timeout_seconds=10)
    sid, chat = str(ref.sandbox_id), str(ref.session_id)
    node.agent.files[(sid, chat, "downloads/report.pdf")] = b"pdf"

    assert _sleep(sandbox, ref) is VmStopOutcome.STOPPED

    save = harness_state.get_session_save(tenant_cache, ref.session_id)
    assert save is not None and save.file_id is not None
    with zipfile.ZipFile(io.BytesIO(node.agent.objects[save.file_id])) as archive:
        assert archive.namelist() == ["downloads/report.pdf"]

    # The next VM restores the chat's save (the empty profile has no file).
    profile_save = harness_state.get_session_save(tenant_cache, ref.sandbox_id)
    assert profile_save is not None and profile_save.file_id is None
    sandbox.browser_call(ref, "status", {}, timeout_seconds=10)
    assert store.downloads == 1


def test_a_stop_does_not_save_browser_uploads(
    tenant_cache: CacheBackend,
    sandbox: FirecrackerHarnessSandbox,
    node: RunningFakeAgent,
    ref: HarnessSandboxRef,
) -> None:
    """Uploads for the file chooser can reach 2 GiB, over the 1 GiB archive
    limit; a save that fails keeps the VM from ever stopping."""
    sandbox.write_file(ref, "browser-uploads/ab12cd34/video.mp4", b"x")
    sandbox.write_file(ref, "notes.txt", b"y")

    assert _sleep(sandbox, ref) is VmStopOutcome.STOPPED

    save = harness_state.get_session_save(tenant_cache, ref.session_id)
    assert save is not None and save.file_id is not None
    with zipfile.ZipFile(io.BytesIO(node.agent.objects[save.file_id])) as archive:
        assert archive.namelist() == [".onyx-top-level/notes.txt"]


def test_clear_browser_data_stops_chrome_and_deletes_the_profile_and_its_save(
    monkeypatch: pytest.MonkeyPatch,
    tenant_cache: CacheBackend,
    sandbox: FirecrackerHarnessSandbox,
    node: RunningFakeAgent,
    store: FakeArchiveStore,
    service: FakeBrowserService,  # noqa: ARG001
    ref: HarnessSandboxRef,
) -> None:
    sid = str(ref.sandbox_id)
    file_id = _saved_profile(tenant_cache, sandbox, node, ref)
    sandbox.browser_call(ref, "status", {}, timeout_seconds=10)
    assert (sid, sid, "chrome/Default/Cookies") in node.agent.files
    node.agent.events.clear()

    with session_save_lock(tenant_cache, ref.sandbox_id) as held:
        assert held
        with pytest.raises(HarnessSandboxError, match="being saved"):
            sandbox.clear_browser_data(ref)

    # The viewer reconnects as soon as the clear stops Chrome. That call must
    # neither restore the old save nor start Chrome on the old profile before
    # the clear ends.
    racers: list[threading.Thread] = []
    outcomes: list[dict[str, JsonValue] | BaseException] = []
    at_profile_lock = threading.Event()
    setup_lock = daemon_harness._session_setup_lock

    def signalling_setup_lock(
        cache: CacheBackend, sandbox_id: UUID, session_id: UUID
    ) -> CacheLock:
        if session_id == ref.sandbox_id and racers:
            at_profile_lock.set()
        return setup_lock(cache, sandbox_id, session_id)

    monkeypatch.setattr(daemon_harness, "_session_setup_lock", signalling_setup_lock)

    def call() -> None:
        try:
            outcomes.append(sandbox.browser_call(ref, "status", {}, timeout_seconds=10))
        except BaseException as e:
            outcomes.append(e)

    delete = store.delete

    def delete_during_a_call(deleted_id: str) -> None:
        racer = threading.Thread(target=call)
        racers.append(racer)
        racer.start()
        assert at_profile_lock.wait(10)
        assert f"browser_start:{sid}" not in node.agent.events
        delete(deleted_id)

    store.delete = delete_during_a_call  # ty: ignore[invalid-assignment]

    try:
        sandbox.clear_browser_data(ref)
    finally:
        for racer in racers:
            racer.join(10)
    assert len(racers) == 1 and not racers[0].is_alive()
    assert outcomes == [{"tab": "t1"}]
    assert node.agent.events == ["browser_discard", f"browser_start:{sid}"]
    assert not [key for key in node.agent.files if key[:2] == (sid, sid)]
    assert harness_state.get_session_save(tenant_cache, ref.sandbox_id) is None
    assert store.deleted == [file_id]
    assert store.downloads == 1


def test_clear_browser_data_on_an_unregistered_node_drops_its_placement(
    tenant_cache: CacheBackend,
    shared_cache: CacheBackend,
    sandbox: FirecrackerHarnessSandbox,
    node: RunningFakeAgent,
    service: FakeBrowserService,  # noqa: ARG001
    ref: HarnessSandboxRef,
) -> None:
    """The clear cannot reach the VM. If its node comes back, the old VM
    with the old profile must not serve the browser again: the next wake
    starts a new attempt, and the node's next report stops the old VM."""
    sid = str(ref.sandbox_id)
    sandbox.browser_call(ref, "status", {}, timeout_seconds=10)
    node.agent.files[(sid, sid, "chrome/Default/Cookies")] = b"x"
    placement = get_sandbox_placement(tenant_cache, ref.sandbox_id)
    assert placement is not None
    shared_cache.delete(registry._NODE_ADDRESS_PREFIX + placement.node_id)

    sandbox.clear_browser_data(ref)

    assert get_sandbox_placement(tenant_cache, ref.sandbox_id) is None
    assert harness_state.last_attempt(tenant_cache, ref.sandbox_id) >= (
        placement.attempt
    )


def test_sandbox_purge_deletes_the_profile_save(
    tenant_cache: CacheBackend,
    sandbox: FirecrackerHarnessSandbox,
    node: RunningFakeAgent,
    store: FakeArchiveStore,
    service: FakeBrowserService,  # noqa: ARG001
    ref: HarnessSandboxRef,
) -> None:
    sid = str(ref.sandbox_id)
    file_id = _saved_profile(tenant_cache, sandbox, node, ref)
    # A save that the saved-session index lost is found by the sandbox ID.
    harness_state.remove_id(
        tenant_cache, harness_state.SAVED_SESSIONS_PREFIX, ref.sandbox_id, sid
    )

    sandbox.purge_sandbox(tenant_id=TENANT_ID, sandbox_id=ref.sandbox_id)

    assert store.deleted == [file_id]
    assert harness_state.get_session_save(tenant_cache, ref.sandbox_id) is None


def test_browser_template_only_for_a_fresh_profile(
    tenant_cache: CacheBackend,
    sandbox: FirecrackerHarnessSandbox,
    node: RunningFakeAgent,
    service: FakeBrowserService,  # noqa: ARG001
    ref: HarnessSandboxRef,
) -> None:
    node.agent.browser_template = True
    standard = node.agent.templates[0]
    standard.version = "tpl-1-0123456789ab"
    standard.compatible = True
    companion = type(standard)()
    companion.CopyFrom(standard)
    companion.version = "browser.0123456789ab"
    node.agent.templates.append(companion)
    sandbox.browser_call(ref, "status", {}, timeout_seconds=10)
    assert node.agent.vms[str(ref.sandbox_id)].template == companion.version
    _saved_profile(tenant_cache, sandbox, node, ref)
    sandbox.browser_call(ref, "status", {}, timeout_seconds=10)
    assert node.agent.vms[str(ref.sandbox_id)].template == standard.version
    assert (str(ref.sandbox_id), True) in node.agent.restores


def test_browser_template_needs_the_agent_opt_in(
    sandbox: FirecrackerHarnessSandbox,
    node: RunningFakeAgent,
    service: FakeBrowserService,  # noqa: ARG001
    ref: HarnessSandboxRef,
) -> None:
    # An older agent lists a cached companion and does not opt in.
    standard = node.agent.templates[0]
    standard.version = "tpl-1-0123456789ab"
    standard.compatible = True
    companion = type(standard)()
    companion.CopyFrom(standard)
    companion.version = "browser.0123456789ab"
    node.agent.templates.append(companion)
    sandbox.browser_call(ref, "status", {}, timeout_seconds=10)
    assert node.agent.vms[str(ref.sandbox_id)].template == standard.version


@pytest.mark.parametrize("companion", [True, False])
def test_failed_profile_flush_keeps_only_a_template_browser_vm(
    tenant_cache: CacheBackend,
    sandbox: FirecrackerHarnessSandbox,
    node: RunningFakeAgent,
    service: FakeBrowserService,  # noqa: ARG001
    ref: HarnessSandboxRef,
    monkeypatch: pytest.MonkeyPatch,
    companion: bool,
) -> None:
    standard = node.agent.templates[0]
    standard.version = "tpl-1-0123456789ab"
    standard.compatible = True
    if companion:
        node.agent.browser_template = True
        browser = type(standard)()
        browser.CopyFrom(standard)
        browser.version = "browser.0123456789ab"
        node.agent.templates.append(browser)
    sandbox.browser_call(ref, "status", {}, timeout_seconds=10)
    sid, chat = str(ref.sandbox_id), str(ref.session_id)
    node.agent.files[(sid, chat, "downloads/report.pdf")] = b"pdf"

    def fail(_daemon: SandboxDaemonClient) -> None:
        raise SandboxDaemonError(
            grpc.StatusCode.INTERNAL,
            "profile flush failed",
            SandboxDaemonErrorReason.INTERNAL,
        )

    monkeypatch.setattr(SandboxDaemonClient, "browser_stop", fail)
    if companion:
        # The profile is still only under /run in the VM.
        assert _sleep(sandbox, ref) is VmStopOutcome.KEPT_NO_CHECKPOINT
        assert harness_state.get_session_save(tenant_cache, ref.sandbox_id) is None
        # The chat work on the VM still gets a checkpoint.
        chat_save = harness_state.get_session_save(tenant_cache, ref.session_id)
        assert chat_save is not None and chat_save.file_id is not None
    else:
        assert _sleep(sandbox, ref) is VmStopOutcome.STOPPED
        assert harness_state.get_session_save(tenant_cache, ref.sandbox_id)
