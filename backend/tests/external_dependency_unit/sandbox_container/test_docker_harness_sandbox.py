"""The container harness sandbox against real Docker containers of the
craft-runtime `container` image.

Build the image first (from the repository root):

    TAG=dev docker buildx bake -f deployment/craft-runtime/docker-bake.hcl \\
        --load container

The tests use `SANDBOX_HARNESS_TEST_IMAGE` (default
`onyxdotapp/craft-runtime:dev-container`) and skip when Docker or the image
is missing. Each container dials a published port on 127.0.0.1. A stub
container on the test network stands in for the egress proxy: it answers
every proxied request with the request's Proxy-Authorization header.
"""

import base64
import os
import threading
import time
from collections.abc import Callable, Generator, Iterator
from typing import cast
from uuid import uuid4

import pytest
from docker import DockerClient
from docker.errors import DockerException, NotFound
from requests.exceptions import RequestException
from sqlalchemy.orm import Session

from onyx.cache.factory import get_cache_backend
from onyx.cache.interface import CacheBackend
from onyx.configs.sandbox_configs import SANDBOX_PROXY_PORT
from onyx.file_store.file_store import get_default_file_store
from onyx.llm.cancellation import AgentCancelled, CancellationSignal, cancellation_scope
from onyx.microvm.registry import get_sandbox_daemon_key
from onyx.server.features.sandbox import fair_use
from onyx.server.features.sandbox.container.docker_runtime import (
    DOCKER_API_VERSION,
    DockerRuntime,
)
from onyx.server.features.sandbox.container.harness_sandbox import (
    ContainerHarnessSandbox,
    IdleStopOutcome,
)
from onyx.server.features.sandbox.container.models import (
    ContainerSpec,
)
from onyx.server.features.sandbox.container.runtime import container_name
from onyx.server.features.sandbox.container.state import (
    get_container_record,
    update_container_record,
)
from onyx.server.features.sandbox.container.tls import new_daemon_credentials
from onyx.server.features.sandbox.container.transfer import FileStoreArchives
from onyx.server.features.sandbox.fair_use import SandboxBusyError
from onyx.server.features.sandbox.firecracker.harness_state import (
    WANTED_PREFIX,
    get_session_save,
    set_mark,
)
from onyx.server.features.sandbox.harness_base import (
    ExecSessionEndedError,
    SandboxFileNotFoundError,
    collect_exec_result,
)
from onyx.server.features.sandbox.labels import LABEL_SANDBOX_ID
from onyx.server.features.sandbox.models import (
    ExecCommandResult,
    ExecEvent,
    HarnessSandboxRef,
    SandboxTier,
    TenantSandboxPlan,
    chat_skill_folder,
)
from onyx.skills import hook_runtime
from onyx.skills.hook_runtime import ActivePluginHook, plugin_root_folder
from onyx.skills.models import PluginHook
from onyx.tools.models import ToolCallException
from onyx.tools.plugin_hooks import ToolPreToolUse, TurnPluginHooks
from onyx.tools.tool_implementations.sandbox.turn import SandboxTurn
from shared_configs.contextvars import POSTGRES_DEFAULT_SCHEMA
from tests.external_dependency_unit.conftest import SandboxSecondsDelta

_DOCKER_SOCKET = os.environ.get("SANDBOX_DOCKER_SOCKET", "/var/run/docker.sock")
_IMAGE = os.environ.get(
    "SANDBOX_HARNESS_TEST_IMAGE", "onyxdotapp/craft-runtime:dev-container"
)
_TENANT = POSTGRES_DEFAULT_SCHEMA
_STUB_PROXY_READY_SECONDS = 60.0
_STUB_PROXY = """
import http.server, sys
class Echo(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = (self.headers.get("Proxy-Authorization") or "").encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *args):
        pass
server = http.server.ThreadingHTTPServer(("0.0.0.0", int(sys.argv[1])), Echo)
print("ready", flush=True)
server.serve_forever()
"""
# The image is amd64; on other hosts it runs emulated and starts slowly.
_START_SECONDS = 180.0


def _docker_and_image() -> bool:
    if not os.path.exists(_DOCKER_SOCKET):
        return False
    try:
        client = DockerClient(base_url=f"unix://{_DOCKER_SOCKET}")
    except DockerException:
        return False
    try:
        client.images.get(_IMAGE)
    except (DockerException, RequestException):
        return False
    finally:
        client.close()
    return True


pytestmark = pytest.mark.skipif(
    not _docker_and_image(),
    reason="needs Docker and the harness test image (see the module docstring)",
)


@pytest.fixture(scope="module")
def docker_client() -> Generator[DockerClient, None, None]:
    client = DockerClient(
        base_url=f"unix://{_DOCKER_SOCKET}", version=DOCKER_API_VERSION
    )
    yield client
    client.close()


@pytest.fixture(scope="module")
def network(docker_client: DockerClient) -> Generator[str, None, None]:
    name = f"onyx-harness-test-{uuid4().hex[:8]}"
    docker_client.networks.create(name, driver="bridge")
    yield name
    docker_client.networks.get(name).remove()


@pytest.fixture(scope="module")
def stub_proxy(docker_client: DockerClient, network: str) -> Generator[str, None, None]:
    """The stand-in egress proxy; its container name is the proxy host."""
    name = f"onyx-harness-test-proxy-{uuid4().hex[:8]}"
    container = docker_client.containers.run(
        _IMAGE,
        name=name,
        entrypoint=["python3", "-c", _STUB_PROXY, str(SANDBOX_PROXY_PORT)],
        command=[],
        network=network,
        detach=True,
    )
    try:
        # The server prints after it binds.
        ready = threading.Event()

        def watch() -> None:
            for line in container.logs(stream=True, follow=True):
                if b"ready" in line:
                    ready.set()
                    return

        threading.Thread(target=watch, daemon=True).start()
        if not ready.wait(_STUB_PROXY_READY_SECONDS):
            raise AssertionError(container.logs().decode())
        yield name
    finally:
        container.remove(force=True)


@pytest.fixture(scope="module")
def proxy_ca_volume(docker_client: DockerClient) -> Generator[str, None, None]:
    """A volume with a proxy CA certificate, as the sandbox proxy makes."""
    name = f"onyx-harness-test-ca-{uuid4().hex[:8]}"
    docker_client.volumes.create(name)
    try:
        docker_client.containers.run(
            _IMAGE,
            # The proxy keeps its key there too.
            entrypoint=["sh", "-c", 'printf "%s" "$CA" > /ca/ca.crt; : > /ca/ca.key'],
            command=[],
            environment={"CA": new_daemon_credentials().cert_pem},
            user="0:0",
            volumes={name: {"bind": "/ca", "mode": "rw"}},
            remove=True,
        )
        yield name
    finally:
        docker_client.volumes.get(name).remove(force=True)


@pytest.fixture(scope="module")
def runtime(
    docker_client: DockerClient, network: str, stub_proxy: str, proxy_ca_volume: str
) -> DockerRuntime:
    return DockerRuntime(
        docker_client=docker_client,
        image=_IMAGE,
        network=network,
        proxy_host=stub_proxy,
        proxy_ca_volume=proxy_ca_volume,
        publish_daemon_port=True,
    )


@pytest.fixture
def sandbox(
    runtime: DockerRuntime,
    db_session: Session,  # noqa: ARG001 - the file store records saves in Postgres.
    initialize_file_store: None,  # noqa: ARG001
    tenant_context: None,  # noqa: ARG001
) -> ContainerHarnessSandbox:
    return ContainerHarnessSandbox(
        runtime=runtime,
        archives=FileStoreArchives(get_default_file_store()),
        idle_timeout_seconds=0,
        start_timeout_seconds=_START_SECONDS,
        turn_end_save_interval_seconds=0,
        orphan_grace_seconds=0,
    )


@pytest.fixture
def tenant_cache() -> CacheBackend:
    return get_cache_backend(tenant_id=_TENANT)


NewRef = Callable[[], HarnessSandboxRef]


@pytest.fixture
def new_ref(
    sandbox: ContainerHarnessSandbox, docker_client: DockerClient
) -> Iterator[NewRef]:
    refs: list[HarnessSandboxRef] = []

    def make() -> HarnessSandboxRef:
        ref = HarnessSandboxRef(
            tenant_id=_TENANT, sandbox_id=uuid4(), session_id=uuid4()
        )
        refs.append(ref)
        return ref

    yield make
    for ref in refs:
        sandbox.purge_sandbox(tenant_id=ref.tenant_id, sandbox_id=ref.sandbox_id)
        for left in docker_client.containers.list(
            all=True, filters={"label": f"{LABEL_SANDBOX_ID}={ref.sandbox_id}"}
        ):
            left.remove(force=True)


def _run(events: Generator[ExecEvent]) -> ExecCommandResult:
    return collect_exec_result(events)


def _make_idle(tenant_cache: CacheBackend, ref: HarnessSandboxRef) -> None:
    update_container_record(
        tenant_cache,
        ref.sandbox_id,
        lambda record: record.model_copy(update={"last_active": 0}),
    )


def _container_names(docker_client: DockerClient, ref: HarnessSandboxRef) -> list[str]:
    return [
        c.name or ""
        for c in docker_client.containers.list(
            all=True, filters={"label": f"{LABEL_SANDBOX_ID}={ref.sandbox_id}"}
        )
    ]


def test_exec_stdin_and_interrupt(
    sandbox: ContainerHarnessSandbox, new_ref: NewRef
) -> None:
    ref = new_ref()
    done = _run(sandbox.exec_command(ref, "echo hello; id -u; pwd"))
    assert done.exit_code == 0
    assert done.head.split() == [
        "hello",
        "20000",
        f"/home/onyx/workspaces/{ref.session_id}",
    ]

    waiting = _run(
        sandbox.exec_command(ref, "read line; echo got $line", yield_time_ms=250)
    )
    assert waiting.session_id is not None
    answered = _run(
        sandbox.write_stdin(ref, waiting.session_id, "abc\n", yield_time_ms=5000)
    )
    assert answered.exit_code == 0
    assert "got abc" in answered.head

    sleeping = _run(sandbox.exec_command(ref, "sleep 300", yield_time_ms=250))
    assert sleeping.session_id is not None
    interrupted = _run(
        sandbox.write_stdin(ref, sleeping.session_id, "\x03", yield_time_ms=5000)
    )
    assert interrupted.session_id is None
    assert interrupted.completion in ("canceled", "signaled")


def test_a_stop_kills_the_command(
    sandbox: ContainerHarnessSandbox, new_ref: NewRef
) -> None:
    ref = new_ref()
    started = _run(sandbox.exec_command(ref, "sleep 300", yield_time_ms=250))
    assert started.session_id is not None
    signal = CancellationSignal()
    stop = threading.Timer(0.5, signal.cancel)
    stop.start()
    begun = time.monotonic()
    with cancellation_scope(signal), pytest.raises(AgentCancelled):
        _run(sandbox.write_stdin(ref, started.session_id, yield_time_ms=30_000))
    stop.join()
    assert time.monotonic() - begun < 10
    assert not sandbox.is_busy(tenant_id=ref.tenant_id, sandbox_id=ref.sandbox_id)


def test_files_and_skills(sandbox: ContainerHarnessSandbox, new_ref: NewRef) -> None:
    ref = new_ref()
    sandbox.write_file(ref, "notes/a.txt", b"alpha")
    assert sandbox.read_file(ref, "notes/a.txt", max_bytes=100) == b"alpha"
    [info, missing] = sandbox.stat_files(ref, ["notes/a.txt", "nope"])
    assert info.exists and info.type == "file"
    assert not missing.exists
    sandbox.delete_listed_files(
        ref, "notes", lambda listing: [e.path for e in listing.entries], max_entries=10
    )
    with pytest.raises(SandboxFileNotFoundError):
        sandbox.read_file(ref, "notes/a.txt", max_bytes=100)

    assert sandbox.install_skill(
        ref,
        "hello",
        "v1",
        {"hello/SKILL.md": b"# hi", "hello/run.sh": b"#!/bin/sh\necho skill\n"},
    )
    assert not sandbox.install_skill(ref, "hello", "v1", {"hello/SKILL.md": b"# hi"})
    ran = _run(sandbox.exec_command(ref, f"{chat_skill_folder('hello')}/run.sh"))
    assert ran.exit_code == 0 and "skill" in ran.head


def test_a_hook_command_reads_stdin_and_env_and_keeps_its_streams_apart(
    sandbox: ContainerHarnessSandbox, new_ref: NewRef
) -> None:
    ref = new_ref()
    assert sandbox.install_skill(
        ref,
        "plugin.guard",
        "v1",
        {"plugin.guard/hooks/check.sh": b"#!/bin/sh\necho checked\n"},
    )
    script = (
        'input=$(cat); echo "in:$input"; echo "root:$CLAUDE_PLUGIN_ROOT"; '
        '"$CLAUDE_PLUGIN_ROOT/hooks/check.sh"; pwd; echo "denied" >&2; exit 2'
    )
    result = sandbox.run_hook_command(
        ref,
        script,
        stdin=b'{"tool_name": "Bash"}',
        env={"CLAUDE_PLUGIN_ROOT": chat_skill_folder("plugin.guard")},
        timeout_seconds=30,
        max_output_bytes=4096,
    )
    assert result.completion == "exited" and result.exit_code == 2
    assert result.stdout.splitlines() == [
        'in:{"tool_name": "Bash"}',
        f"root:{chat_skill_folder('plugin.guard')}",
        "checked",
        f"/home/onyx/workspaces/{ref.session_id}",
    ]
    assert result.stderr == "denied\n"
    assert not result.truncated


def test_a_hook_command_stops_at_its_timeout_and_cuts_its_output(
    sandbox: ContainerHarnessSandbox, new_ref: NewRef
) -> None:
    ref = new_ref()
    slow = sandbox.run_hook_command(
        ref, "sleep 30", stdin=b"", env={}, timeout_seconds=1, max_output_bytes=16
    )
    assert slow.completion == "deadline_exceeded" and slow.exit_code is None
    loud = sandbox.run_hook_command(
        ref,
        "head -c 100 /dev/zero | tr '\\0' x",
        stdin=b"",
        env={},
        timeout_seconds=30,
        max_output_bytes=16,
    )
    assert loud.exit_code == 0
    assert loud.stdout == "x" * 16 and loud.truncated


_GUARD_HOOK = b"""import json, sys
event = json.load(sys.stdin)
command = event["tool_input"]["command"]
if "rm -rf" in command:
    print("rm -rf is not allowed", file=sys.stderr)
    sys.exit(2)
print(json.dumps({"hookSpecificOutput": {
    "hookEventName": "PreToolUse",
    "permissionDecision": "allow",
    "updatedInput": {"command": command + " -la"},
}}))
"""


class _Turn:
    def __init__(self, sandbox: ContainerHarnessSandbox, ref: HarnessSandboxRef):
        self.sandbox = sandbox
        self._ref = ref

    def start_call(self) -> HarnessSandboxRef:
        return self._ref


def test_a_pre_tool_use_hook_denies_or_changes_a_call(
    sandbox: ContainerHarnessSandbox,
    new_ref: NewRef,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ref = new_ref()
    hook = ActivePluginHook(
        plugin_id=uuid4(),
        plugin_name="guard",
        version_id=uuid4(),
        bundle_file_id="unused",
        hook=PluginHook(
            event="PreToolUse",
            matcher="Bash",
            type="command",
            command='python3 "$CLAUDE_PLUGIN_ROOT/hooks/guard.py"',
        ),
    )

    def install(
        sandbox: ContainerHarnessSandbox,
        ref: HarnessSandboxRef,
        active: ActivePluginHook,
    ) -> None:
        folder = plugin_root_folder(active)
        sandbox.install_skill(
            ref,
            folder,
            str(active.version_id),
            {f"{folder}/hooks/guard.py": _GUARD_HOOK},
        )

    monkeypatch.setattr(hook_runtime, "_install_plugin", install)
    step = ToolPreToolUse(
        TurnPluginHooks([hook], cast(SandboxTurn, _Turn(sandbox, ref))),
        ["Bash"],
        can_ask_user=False,
    )
    assert step({"command": "ls"}, run_id="run", call_id="ls") == {"command": "ls -la"}
    with pytest.raises(ToolCallException) as error:
        step({"command": "rm -rf /tmp/work"}, run_id="run", call_id="rm")
    assert error.value.llm_facing_message == (
        "A plugin hook blocked this call: rm -rf is not allowed"
    )


def test_the_proxy_ca_is_in_the_browser_trust_store(
    sandbox: ContainerHarnessSandbox,
    new_ref: NewRef,
    tenant_cache: CacheBackend,
    docker_client: DockerClient,
) -> None:
    ref = new_ref()
    _run(sandbox.exec_command(ref, "true"))
    record = get_container_record(tenant_cache, ref.sandbox_id)
    assert record is not None
    code, out = docker_client.containers.get(record.name).exec_run(
        "sh -c 'ls -A /sandbox-ca && certutil -L -d sql:$HOME/.pki/nssdb'",
        user="onyx-browser",
    )
    assert code == 0 and cast(bytes, out).startswith(b"ca.crt\n"), out
    assert b"sandbox-proxy" in cast(bytes, out)


def test_a_chat_cannot_reach_the_files_of_another_chat(
    sandbox: ContainerHarnessSandbox, new_ref: NewRef
) -> None:
    ref_a = new_ref()
    ref_b = ref_a.model_copy(update={"session_id": uuid4()})
    b, b_results = ref_b.session_id, f"/tmp/onyx/tool-results/{ref_b.session_id}"
    sandbox.write_file(ref_b, "secret.txt", b"secret-b")
    sandbox.write_file(ref_b, f"{b_results}/m1.txt", b"result-b")
    uid_b = _run(sandbox.exec_command(ref_b, "id -u")).head.strip()
    probes = f"""ls /home/onyx/workspaces; cat /home/onyx/workspaces/{b}/secret.txt
        echo x > /home/onyx/workspaces/{b}/planted; ls /tmp/onyx/tool-results
        cat {b_results}/m1.txt; ls /home/onyx/homes/{uid_b}; ls /home/onyx-browser
        cat /run/craft-fc/daemon/key"""
    script = "".join(
        f"({p}) 2>/dev/null >&2 && echo open: {p}\n"
        for line in probes.splitlines()
        for p in line.strip().split("; ")
    )
    # Only A's own uid prints: no probe opens.
    out = _run(sandbox.exec_command(ref_a, f"id -u\n{script}")).head.split()
    assert len(out) == 1 and out != [uid_b], out


def test_egress_is_locked_down(
    sandbox: ContainerHarnessSandbox, new_ref: NewRef
) -> None:
    ref = new_ref()
    blocked = _run(
        sandbox.exec_command(
            ref, "curl --noproxy '*' -sS -m 5 http://1.1.1.1/ >/dev/null"
        )
    )
    assert blocked.exit_code not in (None, 0)


def test_a_command_reaches_the_egress_proxy_with_its_session(
    sandbox: ContainerHarnessSandbox, new_ref: NewRef
) -> None:
    ref = new_ref()
    result = _run(
        sandbox.exec_command(
            ref,
            "curl -sS -m 30 http://example.test/",
            yield_time_ms=60_000,
        )
    )
    assert result.exit_code == 0, result.head
    scheme, _, credentials = result.head.strip().partition(" ")
    assert scheme == "Basic"
    user = base64.b64decode(credentials).decode().partition(":")[0]
    session, _, command = user.partition(".")
    assert session == str(ref.session_id)
    assert len(command) == 32


def test_idle_stop_saves_and_the_next_call_restores(
    sandbox: ContainerHarnessSandbox,
    new_ref: NewRef,
    tenant_cache: CacheBackend,
    docker_client: DockerClient,
) -> None:
    ref = new_ref()
    sandbox.write_file(ref, "work/result.txt", b"kept")
    running = _run(sandbox.exec_command(ref, "sleep 300", yield_time_ms=250))
    assert running.session_id is not None
    first = get_container_record(tenant_cache, ref.sandbox_id)
    assert first is not None

    _make_idle(tenant_cache, ref)
    assert sandbox.stop_if_idle(ref.tenant_id, ref.sandbox_id) is IdleStopOutcome.BUSY
    _run(sandbox.write_stdin(ref, running.session_id, "\x03", yield_time_ms=5000))
    set_mark(tenant_cache, ref.sandbox_id, f"turn:{ref.session_id}", 60)
    _make_idle(tenant_cache, ref)
    assert sandbox.stop_if_idle(ref.tenant_id, ref.sandbox_id) is IdleStopOutcome.BUSY
    sandbox.end_turn(ref)

    later = _run(sandbox.exec_command(ref, "sleep 300", yield_time_ms=250))
    assert later.session_id is not None
    _run(sandbox.write_stdin(ref, later.session_id, "\x03", yield_time_ms=5000))
    # A call in the last start window keeps the sandbox.
    _make_idle(tenant_cache, ref)
    assert sandbox.stop_if_idle(ref.tenant_id, ref.sandbox_id) is IdleStopOutcome.BUSY
    tenant_cache.delete(f"{WANTED_PREFIX}{ref.sandbox_id}")
    assert (
        sandbox.stop_if_idle(ref.tenant_id, ref.sandbox_id) is IdleStopOutcome.STOPPED
    )
    assert get_container_record(tenant_cache, ref.sandbox_id) is None
    assert (
        get_sandbox_daemon_key(tenant_cache, ref.sandbox_id, attempt=first.attempt)
        is None
    )
    assert _container_names(docker_client, ref) == []
    save = get_session_save(tenant_cache, ref.session_id)
    assert save is not None and save.file_id is not None
    assert save.wrapped_data_key
    stored = get_default_file_store().read_file(save.file_id).read()
    assert stored.startswith(b"OXSA")
    assert len(stored) == save.size_bytes != save.plain_size_bytes

    assert sandbox.read_file(ref, "work/result.txt", max_bytes=100) == b"kept"
    second = get_container_record(tenant_cache, ref.sandbox_id)
    assert second is not None and second.attempt == first.attempt + 1


def test_a_start_over_the_fair_use_limit_keeps_the_old_container(
    sandbox: ContainerHarnessSandbox,
    new_ref: NewRef,
    tenant_cache: CacheBackend,
    docker_client: DockerClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The container backend checks the limits before it discards an
    unusable container: a refused start keeps it, and the running one keeps
    serving."""
    monkeypatch.setattr(fair_use, "SANDBOX_FAIR_USE_LIMITS_ENABLED", True)
    monkeypatch.setattr(fair_use, "SANDBOX_NON_PAYING_MAX_PER_TENANT", 2)
    monkeypatch.setattr(fair_use, "SANDBOX_NON_PAYING_CLUSTER_SHARE_PERCENT", 0.0)
    monkeypatch.setattr(
        fair_use,
        "tenant_sandbox_plan",
        lambda _tenant_id: TenantSandboxPlan(tier=SandboxTier.NON_PAYING),
    )
    tenant_cache.delete(fair_use._TENANT_SET_KEY)
    stopped = new_ref()
    running = new_ref()
    assert _run(sandbox.exec_command(stopped, "true")).exit_code == 0
    assert _run(sandbox.exec_command(running, "true")).exit_code == 0
    record = get_container_record(tenant_cache, stopped.sandbox_id)
    assert record is not None
    docker_client.containers.get(record.name).stop(timeout=1)

    monkeypatch.setattr(fair_use, "SANDBOX_NON_PAYING_MAX_PER_TENANT", 1)
    try:
        with pytest.raises(SandboxBusyError):
            _run(sandbox.exec_command(stopped, "true"))
        assert _container_names(docker_client, stopped) == [record.name]
        assert get_container_record(tenant_cache, stopped.sandbox_id) == record
        assert _run(sandbox.exec_command(running, "true")).exit_code == 0
    finally:
        tenant_cache.delete(fair_use._TENANT_SET_KEY)


def test_a_daemon_restart_is_a_new_generation(
    sandbox: ContainerHarnessSandbox,
    new_ref: NewRef,
    tenant_cache: CacheBackend,
    docker_client: DockerClient,
) -> None:
    ref = new_ref()
    running = _run(sandbox.exec_command(ref, "sleep 300", yield_time_ms=250))
    assert running.session_id is not None
    record = get_container_record(tenant_cache, ref.sandbox_id)
    assert record is not None
    docker_client.containers.get(record.name).restart(timeout=1)

    again = _run(sandbox.exec_command(ref, "echo back"))
    assert again.exit_code == 0
    restarted = get_container_record(tenant_cache, ref.sandbox_id)
    assert restarted is not None
    assert restarted.name == record.name
    assert restarted.generation == record.generation + 1
    with pytest.raises(ExecSessionEndedError):
        _run(sandbox.write_stdin(ref, running.session_id))


def test_session_files_survive_a_daemon_restart(
    sandbox: ContainerHarnessSandbox,
    new_ref: NewRef,
    tenant_cache: CacheBackend,
    docker_client: DockerClient,
) -> None:
    """A restart keeps the files: no restore replaces them, and an idle stop
    before the next call saves them."""
    ref = new_ref()
    sandbox.write_file(ref, "draft.txt", b"one")
    _make_idle(tenant_cache, ref)
    tenant_cache.delete(f"{WANTED_PREFIX}{ref.sandbox_id}")
    assert (
        sandbox.stop_if_idle(ref.tenant_id, ref.sandbox_id) is IdleStopOutcome.STOPPED
    )
    # The save has "one"; the new container changes the file, then restarts.
    sandbox.write_file(ref, "draft.txt", b"two")
    record = get_container_record(tenant_cache, ref.sandbox_id)
    assert record is not None
    docker_client.containers.get(record.name).restart(timeout=1)
    assert sandbox.read_file(ref, "draft.txt", max_bytes=10) == b"two"

    sandbox.write_file(ref, "draft.txt", b"three")
    docker_client.containers.get(record.name).restart(timeout=1)
    _make_idle(tenant_cache, ref)
    tenant_cache.delete(f"{WANTED_PREFIX}{ref.sandbox_id}")
    assert (
        sandbox.stop_if_idle(ref.tenant_id, ref.sandbox_id) is IdleStopOutcome.STOPPED
    )
    assert sandbox.read_file(ref, "draft.txt", max_bytes=10) == b"three"


def test_purge_deletes_the_session_and_the_sandbox(
    sandbox: ContainerHarnessSandbox,
    new_ref: NewRef,
    tenant_cache: CacheBackend,
    docker_client: DockerClient,
) -> None:
    ref = new_ref()
    sandbox.write_file(ref, "a.txt", b"a")
    _make_idle(tenant_cache, ref)
    tenant_cache.delete(f"{WANTED_PREFIX}{ref.sandbox_id}")
    assert (
        sandbox.stop_if_idle(ref.tenant_id, ref.sandbox_id) is IdleStopOutcome.STOPPED
    )
    assert get_session_save(tenant_cache, ref.session_id) is not None
    sandbox.write_file(ref, "b.txt", b"b")

    sandbox.purge_session(
        tenant_id=ref.tenant_id, sandbox_id=ref.sandbox_id, session_id=ref.session_id
    )
    assert get_session_save(tenant_cache, ref.session_id) is None
    other = ref.model_copy(update={"session_id": uuid4()})
    gone = _run(
        sandbox.exec_command(other, f"test -e /home/onyx/workspaces/{ref.session_id}")
    )
    assert gone.exit_code == 1

    sandbox.purge_sandbox(tenant_id=ref.tenant_id, sandbox_id=ref.sandbox_id)
    assert get_container_record(tenant_cache, ref.sandbox_id) is None
    assert _container_names(docker_client, ref) == []


def test_the_sweep_deletes_orphans_and_lists_idle_sandboxes(
    sandbox: ContainerHarnessSandbox,
    runtime: DockerRuntime,
    new_ref: NewRef,
    tenant_cache: CacheBackend,
    docker_client: DockerClient,
    sandbox_seconds_delta: SandboxSecondsDelta,
) -> None:
    kept = new_ref()
    _run(sandbox.exec_command(kept, "true"))
    _make_idle(tenant_cache, kept)
    orphan = new_ref()
    name = container_name(orphan.sandbox_id, 1)
    runtime.create(
        ContainerSpec(
            tenant_id=orphan.tenant_id,
            sandbox_id=orphan.sandbox_id,
            attempt=1,
            name=name,
        ),
        new_daemon_credentials(),
        time.monotonic() + _START_SECONDS,
    )

    kept_record = get_container_record(tenant_cache, kept.sandbox_id)
    assert kept_record is not None
    listed = runtime.inspect(kept_record.name)
    assert listed is not None and listed.started_at is not None
    assert listed.started_at >= listed.created_at
    idle = sandbox.sweep(time.monotonic() + 60)
    assert (kept.tenant_id, kept.sandbox_id) in {
        (key.tenant_id, key.sandbox_id) for key in idle
    }
    # The kept container's run time so far is metered; the orphan is not.
    assert sandbox_seconds_delta() > 0
    with pytest.raises(NotFound):
        docker_client.containers.get(name)
    assert _container_names(docker_client, kept) != []
