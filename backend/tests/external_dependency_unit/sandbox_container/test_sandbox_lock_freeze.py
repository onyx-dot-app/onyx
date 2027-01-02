"""A lock holder that freezes for longer than its lease meets its successor.

Real cache and real sandbox code. The container runtime, the guest daemon and
the archive storage are in memory. Each test runs one operation many times.
Run N freezes the operation just before its N-th call to the cache, the
runtime or the daemon: the lock expires, another worker takes over and a user
works in the sandbox. Then the frozen operation goes on.
"""

import hashlib
import time
from collections.abc import Callable, Generator, Iterator
from contextlib import nullcontext
from datetime import UTC, datetime
from typing import IO, Any, cast
from unittest.mock import patch
from uuid import UUID, uuid4

import grpc
import pytest

from onyx.cache.factory import get_cache_backend
from onyx.cache.interface import CacheBackend
from onyx.cache.renewed_lock import LEASE_SECONDS, RenewedCacheLock
from onyx.microvm.agent_client import HostAgentError
from onyx.microvm.daemon_client import SandboxDaemonClient
from onyx.microvm.models import (
    DaemonCaptureSummary,
    DaemonHealth,
    FileEntry,
    FileListing,
    FileType,
    HarnessBackend,
)
from onyx.microvm.registry import get_sandbox_daemon_key
from onyx.server.features.sandbox import daemon_harness
from onyx.server.features.sandbox.container import harness_sandbox
from onyx.server.features.sandbox.container.harness_sandbox import (
    ContainerHarnessSandbox,
    ContainerInstance,
    IdleStopOutcome,
)
from onyx.server.features.sandbox.container.models import (
    ContainerRecord,
    ContainerRuntimeKind,
    ContainerSpec,
    ContainerState,
    DaemonCredentials,
    RuntimeContainer,
)
from onyx.server.features.sandbox.container.runtime import ContainerRuntime
from onyx.server.features.sandbox.container.state import (
    container_lock,
    get_container_record,
    update_container_record,
)
from onyx.server.features.sandbox.container.transfer import FileStoreArchives
from onyx.server.features.sandbox.firecracker.harness_state import (
    WANTED_PREFIX,
    get_session_save,
    sessions_on_instance,
)
from onyx.server.features.sandbox.firecracker.session_saves import (
    SESSION_SAVE_MAX_SECONDS,
)
from onyx.server.features.sandbox.harness_base import HarnessSandboxError
from onyx.server.features.sandbox.harness_selection import choose_backend
from onyx.server.features.sandbox.models import (
    HarnessSandboxRef,
    SandboxProvisionContentionError,
)
from shared_configs.contextvars import POSTGRES_DEFAULT_SCHEMA
from tests.external_dependency_unit.frozen_holder import SteppedCache, Steps

_LOCK_KEY = "sandbox_container:lock:"
_MAX_STEPS = 300


class _Container:
    def __init__(self, spec: ContainerSpec, key: str) -> None:
        self.spec = spec
        self.key = key
        self.generation = 0
        self.answers = True
        self.running = True
        self.content = b""


class _Runtime(ContainerRuntime):
    kind = ContainerRuntimeKind.DOCKER

    def __init__(self, steps: Steps) -> None:
        self.containers: dict[str, _Container] = {}
        self._steps = steps

    @property
    def egress_proxy_address(self) -> str:
        return "proxy.test:8080"

    def prepare(self) -> None:
        self._steps()

    def create(
        self,
        spec: ContainerSpec,
        credentials: DaemonCredentials,
        deadline: float,  # noqa: ARG002
    ) -> str:
        self._steps()
        if spec.name in self.containers:
            raise RuntimeError(f"the container name {spec.name} is in use")
        self.containers[spec.name] = _Container(
            spec, credentials.key.get_secret_value()
        )
        return spec.name

    def inspect(self, name: str) -> RuntimeContainer | None:
        self._steps()
        found = self.containers.get(name)
        if found is None:
            return None
        return RuntimeContainer(
            name=name,
            tenant_id=found.spec.tenant_id,
            sandbox_id=found.spec.sandbox_id,
            attempt=found.spec.attempt,
            state=ContainerState.RUNNING if found.running else ContainerState.FAILED,
            address=name,
            created_at=datetime.now(UTC),
            started_at=datetime.now(UTC),
        )

    def delete(self, name: str) -> None:
        self._steps()
        self.containers.pop(name, None)

    def list_containers(self, deadline: float) -> list[RuntimeContainer]:  # noqa: ARG002
        return []


def _no_answer(message: str) -> HostAgentError:
    return HostAgentError(grpc.StatusCode.UNAVAILABLE, message, None)


class _Daemon:
    def __init__(self, runtime: _Runtime, name: str, key: str, steps: Steps) -> None:
        self._runtime = runtime
        self._name = name
        self._key = key
        self._steps = steps

    def container(self) -> _Container:
        found = self._runtime.containers.get(self._name)
        if found is None or not (found.running and found.answers):
            raise _no_answer("no answer")
        if found.key != self._key:
            raise _no_answer("wrong key")
        return found

    def health(self, timeout: float | None = None) -> DaemonHealth:  # noqa: ARG002
        self._steps()
        generation = self.container().generation
        return DaemonHealth(
            initialized=generation > 0,
            key_set=True,
            version="test",
            generation=generation,
            sandbox_id="",
            running_executions=0,
        )

    def init(self, *, generation: int, **_: object) -> None:
        self._steps()
        self.container().generation = generation

    def list_files(self, *, session_id: str) -> FileListing:  # noqa: ARG002
        self._steps()
        self.container()
        entry = FileEntry(
            path="work.txt",
            name="work.txt",
            type=FileType.REGULAR,
            size=1,
            mode=0o644,
            modified_at=None,
            link_target="",
        )
        return FileListing(entries=[entry], truncated=False)

    def capture_session(
        self, **_: object
    ) -> Generator[bytes, None, DaemonCaptureSummary]:
        self._steps()
        content = self.container().content
        yield content
        return DaemonCaptureSummary(
            size_bytes=len(content),
            sha256=hashlib.sha256(content).hexdigest(),
            roots=["work.txt"],
        )

    def restore_session(self, *, data: IO[bytes], **_: object) -> None:
        self._steps()
        self.container().content = data.read()


class _Archives:
    def __init__(self, steps: Steps) -> None:
        self.files: dict[str, bytes] = {}
        self._steps = steps

    def save(self, data: IO[bytes]) -> str:
        self._steps()
        file_id = str(uuid4())
        self.files[file_id] = data.read()
        return file_id

    def delete(self, file_id: str) -> None:
        self._steps()
        self.files.pop(file_id, None)


class _Sandbox(ContainerHarnessSandbox):
    def __init__(self, world: "_World", steps: Steps) -> None:
        super().__init__(
            runtime=world.runtime,
            archives=cast(FileStoreArchives, world.archives),
            idle_timeout_seconds=0,
            # Shorter than one health poll: a silent daemon gets one try.
            start_timeout_seconds=0.2,
            turn_end_save_interval_seconds=0,
        )
        self._world = world
        self._steps = steps
        self.after_busy_check: Callable[[], None] = lambda: None

    def start(self, ref: HarnessSandboxRef) -> ContainerInstance:
        return self._instance(ref)

    def mark(
        self, cache: CacheBackend, ref: HarnessSandboxRef, instance: ContainerInstance
    ) -> None:
        self._mark_session_set_up(cache, ref, instance)

    def probe(
        self, cache: CacheBackend, ref: HarnessSandboxRef
    ) -> ContainerInstance | None:
        record = get_container_record(cache, ref.sandbox_id)
        if record is None:
            return None
        return self._probe(cache, ref.sandbox_id, record)

    def is_busy(self, *, tenant_id: str, sandbox_id: UUID) -> bool:
        busy = super().is_busy(tenant_id=tenant_id, sandbox_id=sandbox_id)
        self.after_busy_check()
        return busy

    def _daemon(
        self, tenant_cache: CacheBackend, sandbox_id: UUID, record: ContainerRecord
    ) -> SandboxDaemonClient | None:
        key = get_sandbox_daemon_key(tenant_cache, sandbox_id, attempt=record.attempt)
        if key is None:
            return None
        daemon = _Daemon(
            self._world.runtime, record.name, key.get_secret_value(), self._steps
        )
        return cast(SandboxDaemonClient, daemon)


class _World:
    """One user's sandbox, the frozen worker and its successor."""

    def __init__(self) -> None:
        self.steps = Steps()
        self.cache = get_cache_backend(tenant_id=POSTGRES_DEFAULT_SCHEMA)
        self.runtime = _Runtime(self.steps)
        self.archives = _Archives(self.steps)
        self.sandbox = _Sandbox(self, self.steps)
        self.ref = HarnessSandboxRef(
            tenant_id=POSTGRES_DEFAULT_SCHEMA, sandbox_id=uuid4(), session_id=uuid4()
        )
        self.used: _Container | None = None

    def record(self) -> ContainerRecord:
        record = get_container_record(self.cache, self.ref.sandbox_id)
        assert record is not None
        return record

    def container(self) -> _Container:
        return self.runtime.containers[self.record().name]

    def work(self, content: bytes) -> None:
        """A turn of the user: the call finds or starts the sandbox and
        writes a file."""
        self.sandbox.begin_turn(self.ref)
        instance = self.sandbox.start(self.ref)
        self.sandbox.mark(self.cache, self.ref, instance)
        daemon = cast(_Daemon, instance.daemon)
        daemon.container().content = content
        self.used = daemon.container()
        self.sandbox.end_turn(self.ref)

    def make_idle(self) -> None:
        self.cache.delete(f"{WANTED_PREFIX}{self.ref.sandbox_id}")
        self.last_used_long_ago()

    def last_used_long_ago(self) -> None:
        update_container_record(
            self.cache,
            self.ref.sandbox_id,
            lambda record: record.model_copy(update={"last_active": 0}),
        )

    def take_over(self) -> None:
        self.cache.delete(_LOCK_KEY + str(self.ref.sandbox_id))
        after_the_lease = time.time() + LEASE_SECONDS + 1
        with patch.object(time, "time", return_value=after_the_lease):
            self.work(b"new work")

    def assert_the_user_keeps_the_sandbox(self) -> None:
        assert self.used is not None
        assert list(self.runtime.containers.values()) == [self.used]
        assert self.container() is self.used
        assert self.used.content == b"new work"
        instance = self.sandbox.probe(self.cache, self.ref)
        assert instance is not None
        assert self.ref.session_id in sessions_on_instance(
            self.cache, self.ref.sandbox_id, instance.files_identity
        )


@pytest.fixture(autouse=True)
def _no_admission(tenant_context: None) -> Iterator[None]:  # noqa: ARG001
    with patch.object(
        harness_sandbox, "sandbox_start_admission", lambda *_a, **_k: nullcontext()
    ):
        yield


def _freeze_everywhere(
    set_up: Callable[[_World], None],
    operation: Callable[[_World], object],
    after_freeze: Callable[[_World], None] = _World.take_over,
    check: Callable[[_World], None] = _World.assert_the_user_keeps_the_sandbox,
) -> int:
    """Returns the number of places where the operation was frozen."""
    for freeze_at in range(1, _MAX_STEPS):
        world = _World()
        set_up(world)
        world.steps.freeze_at = freeze_at
        frozen: list[bool] = []

        def on_freeze(world: _World = world, frozen: list[bool] = frozen) -> None:
            frozen.append(True)
            after_freeze(world)

        world.steps.on_freeze = on_freeze
        stepped = SteppedCache(world.cache, world.steps)
        with (
            patch.object(harness_sandbox, "get_cache_backend", return_value=stepped),
            patch.object(daemon_harness, "get_cache_backend", return_value=stepped),
        ):
            world.steps.active = True
            try:
                operation(world)
            except (SandboxProvisionContentionError, HarnessSandboxError):
                pass
            finally:
                world.steps.active = False
        if not frozen:
            return freeze_at - 1
        try:
            check(world)
        except (AssertionError, KeyError) as e:
            raise AssertionError(f"frozen before call {freeze_at}: {e!r}") from e
    raise AssertionError("the operation did not end")


def _start(world: _World) -> None:
    world.sandbox.start(world.ref)


def _stop(world: _World) -> None:
    world.sandbox.stop_if_idle(world.ref.tenant_id, world.ref.sandbox_id)


def _dead_container(world: _World) -> None:
    world.work(b"old work")
    world.container().running = False


def _restarted_daemon(world: _World) -> None:
    world.work(b"old work")
    world.container().generation = 0


def _idle(world: _World) -> None:
    world.work(b"old work")
    world.make_idle()


def _idle_with_a_restarted_daemon(world: _World) -> None:
    _restarted_daemon(world)
    world.make_idle()


def _silent_daemon(world: _World) -> None:
    """The daemon answers again when the successor asks."""
    world.work(b"old work")
    world.last_used_long_ago()
    world.container().answers = False


def _answer_and_take_over(world: _World) -> None:
    for container in world.runtime.containers.values():
        container.answers = True
    world.take_over()


@pytest.mark.parametrize(
    ("set_up", "operation", "after_freeze"),
    [
        pytest.param(lambda _world: None, _start, _World.take_over, id="first-start"),
        pytest.param(_dead_container, _start, _World.take_over, id="replace"),
        pytest.param(_restarted_daemon, _start, _World.take_over, id="init-again"),
        pytest.param(_silent_daemon, _start, _answer_and_take_over, id="silent-daemon"),
        pytest.param(_idle, _stop, _World.take_over, id="idle-stop"),
        pytest.param(
            _idle_with_a_restarted_daemon, _stop, _World.take_over, id="idle-stop-init"
        ),
    ],
)
def test_a_frozen_holder_does_not_harm_its_successor(
    set_up: Callable[[_World], None],
    operation: Callable[[_World], object],
    after_freeze: Callable[[_World], None],
) -> None:
    assert _freeze_everywhere(set_up, operation, after_freeze) > 5


def test_a_frozen_stop_does_not_save_over_a_newer_save() -> None:
    def successor_saves_and_stops(world: _World) -> None:
        world.take_over()
        world.make_idle()
        _stop(world)

    def check(world: _World) -> None:
        """The new work is in the container or in the last save."""
        record = get_container_record(world.cache, world.ref.sandbox_id)
        if record is not None:
            assert world.runtime.containers[record.name].content == b"new work"
            return
        save = get_session_save(world.cache, world.ref.session_id)
        assert save is not None and save.file_id is not None
        assert world.archives.files[save.file_id] == b"new work"
        assert world.runtime.containers == {}

    assert _freeze_everywhere(_idle, _stop, successor_saves_and_stops, check) > 5


def test_a_frozen_session_mark_keeps_the_marks_of_the_new_container() -> None:
    def set_up(world: _World) -> None:
        world.work(b"old work")

    def mark(world: _World) -> None:
        instance = ContainerInstance(world.record(), cast(SandboxDaemonClient, None))
        stepped = cast(CacheBackend, SteppedCache(world.cache, world.steps))
        other = world.ref.model_copy(update={"session_id": uuid4()})
        world.sandbox.mark(stepped, other, instance)

    def replace_and_take_over(world: _World) -> None:
        world.container().running = False
        world.take_over()

    assert _freeze_everywhere(set_up, mark, replace_and_take_over) > 3


def test_an_idle_stop_keeps_a_container_that_a_turn_touches_at_the_end() -> None:
    """The turn begins after the last busy check, before the record goes."""
    world = _World()
    _idle(world)
    checks: list[int] = []

    def begin_turn_after_the_last_check() -> None:
        checks.append(1)
        if len(checks) == 2:
            world.sandbox.begin_turn(world.ref)

    world.sandbox.after_busy_check = begin_turn_after_the_last_check
    outcome = world.sandbox.stop_if_idle(world.ref.tenant_id, world.ref.sandbox_id)

    assert len(checks) == 3
    assert outcome is IdleStopOutcome.BUSY
    assert world.container().content == b"old work"


def test_a_start_keeps_a_recorded_container_that_its_successor_uses() -> None:
    """The write of the record takes effect, but its answer is lost."""
    world = _World()
    real_set = harness_sandbox.set_container_record

    def lose_the_answer(*args: Any, **kwargs: Any) -> None:
        real_set(*args, **kwargs)
        with patch.object(harness_sandbox, "set_container_record", real_set):
            world.take_over()
        raise ConnectionError("no answer")

    with (
        patch.object(harness_sandbox, "set_container_record", lose_the_answer),
        pytest.raises(SandboxProvisionContentionError),
    ):
        world.sandbox.start(world.ref)
    world.assert_the_user_keeps_the_sandbox()


def test_calls_stay_on_the_container_backend_during_a_replacement() -> None:
    world = _World()
    _dead_container(world)
    chosen: list[HarnessBackend] = []
    real_delete = world.runtime.delete

    def delete(name: str) -> None:
        assert get_container_record(world.cache, world.ref.sandbox_id) is None
        chosen.append(
            choose_backend(
                world.ref.tenant_id,
                world.ref.sandbox_id,
                firecracker_available=lambda: True,
            )
        )
        real_delete(name)

    with patch.object(world.runtime, "delete", delete):
        world.sandbox.start(world.ref)
    assert chosen == [HarnessBackend.CONTAINER]


def test_the_container_lock_of_a_killed_holder_ends_with_its_lease() -> None:
    cache = get_cache_backend(tenant_id=POSTGRES_DEFAULT_SCHEMA)
    sandbox_id = uuid4()
    lock = container_lock(cache, sandbox_id, 600)
    assert isinstance(lock, RenewedCacheLock)
    assert lock.acquire(blocking=False)
    try:
        assert cache.ttl(_LOCK_KEY + str(sandbox_id)) <= LEASE_SECONDS
        lock.extend(SESSION_SAVE_MAX_SECONDS)
        assert cache.ttl(_LOCK_KEY + str(sandbox_id)) <= LEASE_SECONDS
    finally:
        lock.release()
