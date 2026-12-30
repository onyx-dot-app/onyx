"""Container implementation of `HarnessSandbox`: one container per user
sandbox, without KVM. A `ContainerRuntime` runs it: a Kubernetes pod
(`PodRuntime`) or a Docker container on Compose (`DockerRuntime`).

The shared guest daemon logic is `DaemonHarnessSandbox`; this module adds
the container hooks. A call finds the sandbox's container record and checks
the daemon (Health); else, under the sandbox's container lock, it starts the
daemon again (a new generation: Init) or creates a new container (a new
attempt, with a new key and TLS certificate). Sessions save to and restore
from the file store through the daemon (`FileStoreSessionTransfer`). A
Celery sweep stops idle containers after it saves their sessions
(`stop_if_idle`) and deletes containers that no record names
(`sweep`).
"""

import time
from collections.abc import Callable
from datetime import UTC, datetime
from enum import Enum
from functools import partial
from uuid import UUID

from pydantic import JsonValue

from onyx.cache.factory import get_cache_backend
from onyx.cache.interface import CacheBackend, CacheLock, CacheLockLostError
from onyx.configs.sandbox_configs import (
    SANDBOX_HARNESS_IDLE_TIMEOUT_SECONDS,
    SANDBOX_HARNESS_START_TIMEOUT_SECONDS,
    SANDBOX_RESOURCE_GRACE_SECONDS,
)
from onyx.microvm.agent_client import HostAgentError
from onyx.microvm.configs import SANDBOX_FC_TURN_END_SAVE_INTERVAL_SECONDS
from onyx.microvm.daemon_client import SandboxDaemonClient, SandboxDaemonError
from onyx.microvm.models import DaemonHealth, HarnessBackend
from onyx.microvm.registry import (
    clear_sandbox_daemon_key,
    get_sandbox_daemon_key,
    set_sandbox_daemon_key,
)
from onyx.server.features.sandbox.container.models import (
    ContainerRecord,
    ContainerSpec,
    ContainerState,
    RuntimeContainer,
)
from onyx.server.features.sandbox.container.runtime import (
    ContainerRuntime,
    container_name,
)
from onyx.server.features.sandbox.container.state import (
    clear_container_record,
    container_lock,
    get_container_record,
    set_container_record,
    update_container_record,
)
from onyx.server.features.sandbox.container.tls import (
    DaemonChannelPool,
    new_daemon_credentials,
)
from onyx.server.features.sandbox.container.transfer import (
    FileStoreArchives,
    FileStoreSessionTransfer,
)
from onyx.server.features.sandbox.daemon_harness import (
    DaemonHarnessSandbox,
    RunningInstance,
)
from onyx.server.features.sandbox.fair_use import (
    is_idle_for_tenant,
    mark_container_seen,
    sandbox_start_admission,
)
from onyx.server.features.sandbox.firecracker.harness_state import (
    claim_next_attempt,
    mark_session_on_instance,
    note_wanted,
    sessions_on_instance,
    wanted_since,
)
from onyx.server.features.sandbox.firecracker.session_saves import (
    SESSION_SAVE_MAX_SECONDS,
    SessionTransfer,
    save_instance_sessions,
)
from onyx.server.features.sandbox.harness_base import (
    EXEC_DEFAULT_ENV,
    BrowserStream,
    HarnessSandboxError,
)
from onyx.server.features.sandbox.models import (
    HarnessSandboxKey,
    HarnessSandboxRef,
    RunningSandbox,
    SandboxProvisionContentionError,
)
from onyx.server.features.sandbox.usage_metering import meter_running_sandboxes
from onyx.utils.logger import setup_logger

logger = setup_logger()

# Health of a recorded daemon on each call; a slow answer takes the start
# path, which waits longer.
_HEALTH_TIMEOUT_SECONDS = 5.0
_HEALTH_POLL_SECONDS = 0.25
_LOCK_HOLD_SECONDS = 10 * 60.0
_NO_BROWSER = "The browser is not available in container sandboxes yet."


class _StillUsedError(Exception):
    """A call uses the sandbox that an idle stop wanted to delete."""


class IdleStopOutcome(str, Enum):
    NOT_RUNNING = "not_running"
    NOT_IDLE = "not_idle"
    NO_SAVES = "no_saves"
    LOCKED = "locked"
    BUSY = "busy"
    KEPT = "kept"
    STOPPED = "stopped"


class ContainerInstance(RunningInstance):
    """A running container daemon and the record that names it."""

    def __init__(self, record: ContainerRecord, daemon: SandboxDaemonClient) -> None:
        super().__init__(
            daemon=daemon, attempt=record.attempt, generation=record.generation
        )
        self.record = record

    @property
    def files_identity(self) -> tuple[int, int]:
        # Session files live as long as the container (Docker writable
        # layer, pod emptyDir): a daemon restart keeps them.
        return (self.attempt, 0)


class ContainerHarnessSandbox(DaemonHarnessSandbox[ContainerInstance]):
    def __init__(
        self,
        *,
        runtime: ContainerRuntime,
        archives: FileStoreArchives | None,
        idle_timeout_seconds: int = SANDBOX_HARNESS_IDLE_TIMEOUT_SECONDS,
        start_timeout_seconds: float = SANDBOX_HARNESS_START_TIMEOUT_SECONDS,
        turn_end_save_interval_seconds: int = SANDBOX_FC_TURN_END_SAVE_INTERVAL_SECONDS,
        orphan_grace_seconds: int = SANDBOX_RESOURCE_GRACE_SECONDS,
    ) -> None:
        super().__init__(
            archive_store=archives,
            turn_end_save_interval_seconds=turn_end_save_interval_seconds,
        )
        self.runtime = runtime
        # None: no session saves, so no idle stop.
        self._file_archives = archives
        self._idle_timeout = idle_timeout_seconds
        self._start_timeout = start_timeout_seconds
        self._orphan_grace = orphan_grace_seconds
        self._channels = DaemonChannelPool()

    def _daemon(
        self, tenant_cache: CacheBackend, sandbox_id: UUID, record: ContainerRecord
    ) -> SandboxDaemonClient | None:
        key = get_sandbox_daemon_key(tenant_cache, sandbox_id, attempt=record.attempt)
        if key is None:
            return None
        return SandboxDaemonClient(
            self._channels.channel(record.address, record.cert_pem),
            sandbox_id=str(sandbox_id),
            sandboxd_key=key,
        )

    def _probe(
        self, tenant_cache: CacheBackend, sandbox_id: UUID, record: ContainerRecord
    ) -> ContainerInstance | None:
        """The recorded instance when its daemon answers as it. Raises the
        daemon's errors (no answer)."""
        if record.runtime is not self.runtime.kind:
            return None
        daemon = self._daemon(tenant_cache, sandbox_id, record)
        if daemon is None:
            return None
        health = daemon.health(timeout=_HEALTH_TIMEOUT_SECONDS)
        if health.initialized and health.generation == record.generation:
            return ContainerInstance(record, daemon)
        return None

    def _wait_for_health(
        self, daemon: SandboxDaemonClient, deadline: float
    ) -> DaemonHealth | None:
        while True:
            try:
                return daemon.health(timeout=_HEALTH_TIMEOUT_SECONDS)
            except (HostAgentError, SandboxDaemonError):
                if time.monotonic() + _HEALTH_POLL_SECONDS >= deadline:
                    return None
            time.sleep(_HEALTH_POLL_SECONDS)

    def _initialize(
        self,
        tenant_cache: CacheBackend,
        sandbox_id: UUID,
        record: ContainerRecord,
        deadline: float,
        lock: CacheLock,
    ) -> ContainerInstance | None:
        """Init the daemon as a new generation unless it runs as the
        recorded one. None when it does not answer by `deadline`. Hold the
        container lock."""
        daemon = self._daemon(tenant_cache, sandbox_id, record)
        if daemon is None:
            return None
        health = self._wait_for_health(daemon, deadline)
        if health is None:
            return None
        if health.initialized and health.generation == record.generation:
            return ContainerInstance(record, daemon)
        generation = max(record.generation, health.generation) + 1
        _confirm_held(lock)
        daemon.init(
            generation=generation,
            scratch_gib=0,
            # No secrets: the egress proxy injects them.
            env=dict(EXEC_DEFAULT_ENV),
            session_ids=[],
        )
        record = record.model_copy(
            update={"generation": generation, "last_active": int(time.time())}
        )
        set_container_record(
            tenant_cache, sandbox_id, record, confirm_held=partial(_confirm_held, lock)
        )
        logger.info(
            "sandbox_container_initialized sandbox=%s name=%s generation=%d",
            sandbox_id,
            record.name,
            generation,
        )
        return ContainerInstance(record, daemon)

    def _create(
        self, tenant_cache: CacheBackend, sandbox: HarnessSandboxKey, lock: CacheLock
    ) -> ContainerInstance:
        """A new container (the next attempt) with a new key and certificate.
        Hold the container lock. The start budget begins after the image
        pull, which can take minutes."""
        sandbox_id = sandbox.sandbox_id
        self.runtime.prepare()
        _renew_lock(lock, _LOCK_HOLD_SECONDS)
        confirm_held = partial(_confirm_held, lock)
        deadline = time.monotonic() + self._start_timeout
        attempt = claim_next_attempt(tenant_cache, sandbox_id, confirm_held)
        credentials = new_daemon_credentials()
        set_sandbox_daemon_key(
            tenant_cache,
            sandbox_id,
            attempt=attempt,
            key=credentials.key,
            confirm_held=confirm_held,
        )
        name = container_name(sandbox_id, attempt)
        try:
            address = self.runtime.create(
                ContainerSpec(
                    tenant_id=sandbox.tenant_id,
                    sandbox_id=sandbox_id,
                    attempt=attempt,
                    name=name,
                ),
                credentials,
                deadline,
            )
            record = ContainerRecord(
                runtime=self.runtime.kind,
                name=name,
                address=address,
                attempt=attempt,
                generation=0,
                cert_pem=credentials.cert_pem,
                last_active=int(time.time()),
            )
            # Before Init: the orphan sweep keeps a container with a record.
            set_container_record(
                tenant_cache, sandbox_id, record, confirm_held=confirm_held
            )
        except BaseException:
            self._discard(tenant_cache, sandbox_id, name, attempt)
            raise
        try:
            instance = self._initialize(
                tenant_cache, sandbox_id, record, deadline, lock
            )
            if instance is None:
                raise HarnessSandboxError(
                    "The sandbox started, but its daemon did not answer in time. "
                    "Run the call again."
                )
        except BaseException:
            # The record names the container now, so the next lock holder may
            # use it.
            self._discard(tenant_cache, sandbox_id, name, attempt, confirm_held)
            raise
        return instance

    def _discard(
        self,
        tenant_cache: CacheBackend,
        sandbox_id: UUID,
        name: str,
        attempt: int,
        confirm_unused: Callable[[], None] | None = None,
    ) -> None:
        """Delete a container and its records; a failed delete leaves an
        orphan for the sweep. `confirm_unused` raises when the container must
        stay. The record goes first then: from there on no call can use the
        container, also when this process is frozen before the delete."""
        if confirm_unused is not None:
            clear_container_record(
                tenant_cache, sandbox_id, name=name, confirm_held=confirm_unused
            )
        try:
            self.runtime.delete(name)
        except Exception:
            logger.warning(
                "sandbox_container_delete_failed name=%s", name, exc_info=True
            )
        clear_container_record(tenant_cache, sandbox_id, name=name)
        clear_sandbox_daemon_key(tenant_cache, sandbox_id, attempt=attempt)

    def _start(
        self, tenant_cache: CacheBackend, sandbox: HarnessSandboxKey
    ) -> ContainerInstance:
        sandbox_id = sandbox.sandbox_id
        lock = container_lock(tenant_cache, sandbox_id, _LOCK_HOLD_SECONDS)
        if not lock.acquire(blocking_timeout=self._start_timeout):
            raise SandboxProvisionContentionError(
                f"sandbox {sandbox_id} is starting or stopping on another worker"
            )
        try:
            deadline = time.monotonic() + self._start_timeout
            record = get_container_record(tenant_cache, sandbox_id)
            if record is not None and record.runtime is not self.runtime.kind:
                clear_container_record(tenant_cache, sandbox_id, name=record.name)
                record = None
            if record is not None:
                try:
                    instance = self._probe(tenant_cache, sandbox_id, record)
                except (HostAgentError, SandboxDaemonError):
                    instance = None
                if instance is not None:
                    return instance
                found = self.runtime.inspect(record.name)
                if found is not None and found.state is ContainerState.RUNNING:
                    record = (
                        self._moved(tenant_cache, sandbox_id, record, found) or record
                    )
                    instance = self._initialize(
                        tenant_cache, sandbox_id, record, deadline, lock
                    )
                    if instance is not None:
                        return instance
            # Before the discard: a refused start keeps the old container.
            with sandbox_start_admission(
                sandbox.tenant_id,
                sandbox_id,
                backend=HarnessBackend.CONTAINER,
                start_may_run=lambda: (
                    get_container_record(tenant_cache, sandbox_id) is not None
                ),
            ):
                if record is not None:
                    logger.info(
                        "sandbox_container_replaced sandbox=%s name=%s",
                        sandbox_id,
                        record.name,
                    )
                    self._discard(
                        tenant_cache,
                        sandbox_id,
                        record.name,
                        record.attempt,
                        partial(_confirm_held, lock),
                    )
                return self._create(tenant_cache, sandbox, lock)
        except CacheLockLostError as e:
            raise SandboxProvisionContentionError(
                f"sandbox {sandbox_id} was started on another worker"
            ) from e
        finally:
            _release(lock)

    def _instance(self, sandbox: HarnessSandboxKey) -> ContainerInstance:
        tenant_cache = get_cache_backend(tenant_id=sandbox.tenant_id)
        note_wanted(tenant_cache, sandbox.sandbox_id)
        record = get_container_record(tenant_cache, sandbox.sandbox_id)
        if record is not None:
            try:
                instance = self._probe(tenant_cache, sandbox.sandbox_id, record)
            except (HostAgentError, SandboxDaemonError):
                instance = None
            if instance is not None:
                return instance
        return self._start(tenant_cache, sandbox)

    def _instance_if_running(
        self, tenant_cache: CacheBackend, sandbox_id: UUID
    ) -> ContainerInstance | None:
        record = get_container_record(tenant_cache, sandbox_id)
        if record is None:
            return None
        try:
            return self._probe(tenant_cache, sandbox_id, record)
        except (HostAgentError, SandboxDaemonError):
            found = self.runtime.inspect(record.name)
            if found is None or found.state is ContainerState.FAILED:
                return None
            moved = self._moved(tenant_cache, sandbox_id, record, found)
            if moved is None:
                raise
            return self._probe(tenant_cache, sandbox_id, moved)

    def _moved(
        self,
        tenant_cache: CacheBackend,
        sandbox_id: UUID,
        record: ContainerRecord,
        found: RuntimeContainer,
    ) -> ContainerRecord | None:
        """The record with the container's new address (a restart can move a
        published port); None when the address is the same."""
        address = found.address
        if not address or address == record.address:
            return None
        # Only the address: another worker may have written a newer generation.
        update_container_record(
            tenant_cache,
            sandbox_id,
            lambda current: (
                current.model_copy(update={"address": address})
                if current.name == record.name and current.address != address
                else None
            ),
        )
        current = get_container_record(tenant_cache, sandbox_id)
        if current is not None and current.name == record.name:
            return current
        return record.model_copy(update={"address": address})

    def _transfer(self, instance: ContainerInstance) -> SessionTransfer | None:
        if self._file_archives is None:
            return None
        return FileStoreSessionTransfer(instance.daemon, self._file_archives)

    def _mark_session_set_up(
        self,
        tenant_cache: CacheBackend,
        ref: HarnessSandboxRef,
        instance: ContainerInstance,
    ) -> None:
        lock = container_lock(tenant_cache, ref.sandbox_id, _LOCK_HOLD_SECONDS)
        if not lock.acquire(blocking_timeout=self._start_timeout):
            raise SandboxProvisionContentionError(
                f"sandbox {ref.sandbox_id} is stopping on another worker"
            )
        try:
            record = get_container_record(tenant_cache, ref.sandbox_id)
            if (
                record is None
                or record.name != instance.record.name
                or record.attempt != instance.attempt
            ):
                raise HarnessSandboxError(
                    "The sandbox stopped while this session was set up. "
                    "Run the call again."
                )
            mark_session_on_instance(
                tenant_cache,
                ref.sandbox_id,
                ref.session_id,
                instance.files_identity,
                confirm_held=partial(_confirm_held, lock),
            )
        except CacheLockLostError as e:
            raise SandboxProvisionContentionError(
                f"sandbox {ref.sandbox_id} was changed on another worker"
            ) from e
        finally:
            _release(lock)

    def _stop(
        self, tenant_id: str, tenant_cache: CacheBackend, sandbox_id: UUID
    ) -> None:
        lock = container_lock(tenant_cache, sandbox_id, _LOCK_HOLD_SECONDS)
        held = lock.acquire(blocking_timeout=self._start_timeout)
        if not held:
            # A purge does not wait for a stuck holder; the purge mark keeps
            # a container that starts after this unsaved, and the sweep
            # deletes it without a record.
            logger.warning(
                "sandbox_container_purge_without_lock tenant=%s sandbox=%s",
                tenant_id,
                sandbox_id,
            )
        try:
            record = get_container_record(tenant_cache, sandbox_id)
            if record is None or record.runtime is not self.runtime.kind:
                return
            try:
                self.runtime.delete(record.name)
            finally:
                clear_container_record(tenant_cache, sandbox_id, name=record.name)
        finally:
            if held:
                _release(lock)

    def _forget_sandbox(self, tenant_cache: CacheBackend, sandbox_id: UUID) -> None:
        clear_container_record(tenant_cache, sandbox_id)
        clear_sandbox_daemon_key(tenant_cache, sandbox_id)

    def _egress_proxy_address(self) -> str:
        return self.runtime.egress_proxy_address

    def touch(self, ref: HarnessSandboxRef) -> None:
        now = int(time.time())
        update_container_record(
            get_cache_backend(tenant_id=ref.tenant_id),
            ref.sandbox_id,
            lambda record: (
                record.model_copy(update={"last_active": now})
                if record.last_active < now
                else None
            ),
        )

    # Browser: the browser service is reachable only through the Firecracker
    # agent's Dial.

    def browser_call(
        self,
        ref: HarnessSandboxRef,  # noqa: ARG002
        method: str,  # noqa: ARG002
        params: dict[str, JsonValue],  # noqa: ARG002
        *,
        timeout_seconds: float,  # noqa: ARG002
        upload_paths: list[str] | None = None,  # noqa: ARG002
    ) -> dict[str, JsonValue]:
        raise HarnessSandboxError(_NO_BROWSER)

    def browser_stage_upload(
        self,
        ref: HarnessSandboxRef,  # noqa: ARG002
        paths: list[str],  # noqa: ARG002
        *,
        timeout_seconds: float,  # noqa: ARG002
    ) -> list[str]:
        raise HarnessSandboxError(_NO_BROWSER)

    async def open_browser_stream(self, ref: HarnessSandboxRef) -> BrowserStream:  # noqa: ARG002
        raise HarnessSandboxError(_NO_BROWSER)

    # Idle stop and orphans (Celery: tasks/sandbox/tasks.py)

    def _idle(self, tenant_id: str, sandbox_id: UUID, record: ContainerRecord) -> bool:
        return is_idle_for_tenant(
            tenant_id, sandbox_id, time.time() - record.last_active, self._idle_timeout
        )

    def stop_if_idle(self, tenant_id: str, sandbox_id: UUID) -> IdleStopOutcome:
        """Save every session, then delete the container, while it is idle
        and not busy. A call that asks for the sandbox during the saves
        cancels the stop."""
        tenant_cache = get_cache_backend(tenant_id=tenant_id)
        record = get_container_record(tenant_cache, sandbox_id)
        if record is None or record.runtime is not self.runtime.kind:
            return IdleStopOutcome.NOT_RUNNING
        if not self._idle(tenant_id, sandbox_id, record):
            return IdleStopOutcome.NOT_IDLE
        if self._file_archives is None:
            return IdleStopOutcome.NO_SAVES
        lock = container_lock(tenant_cache, sandbox_id, _LOCK_HOLD_SECONDS)
        if not lock.acquire(blocking=False):
            return IdleStopOutcome.LOCKED
        try:
            record = get_container_record(tenant_cache, sandbox_id)
            if record is None:
                return IdleStopOutcome.NOT_RUNNING
            if not self._idle(tenant_id, sandbox_id, record):
                return IdleStopOutcome.NOT_IDLE
            # A call that wanted the sandbox may still wait for this lock.
            since = time.time() - self._start_timeout

            def cancelled() -> bool:
                return wanted_since(tenant_cache, sandbox_id, since)

            if cancelled():
                return IdleStopOutcome.BUSY
            try:
                # Before the busy check: it waits for a restarting daemon.
                instance = self._instance_for_save(
                    tenant_cache, sandbox_id, record, lock
                )
            except CacheLockLostError:
                raise
            except Exception:
                logger.warning(
                    "sandbox_container_idle_check_failed sandbox=%s",
                    sandbox_id,
                    exc_info=True,
                )
                return IdleStopOutcome.KEPT
            if self.is_busy(tenant_id=tenant_id, sandbox_id=sandbox_id):
                return IdleStopOutcome.BUSY
            if instance is not None:
                transfer = self._transfer(instance)
                if transfer is None:
                    return IdleStopOutcome.NO_SAVES
                if not save_instance_sessions(
                    tenant_id,
                    tenant_cache,
                    instance.daemon,
                    transfer,
                    self._file_archives,
                    sandbox_id,
                    sessions_on_instance(
                        tenant_cache, sandbox_id, instance.files_identity
                    ),
                    cancelled=cancelled,
                    renew_lease=lambda: _renew_lock(lock, SESSION_SAVE_MAX_SECONDS),
                ):
                    return IdleStopOutcome.KEPT

            def confirm_unused() -> None:
                if cancelled() or self.is_busy(
                    tenant_id=tenant_id, sandbox_id=sandbox_id
                ):
                    raise _StillUsedError
                _confirm_held(lock)

            self._discard(
                tenant_cache, sandbox_id, record.name, record.attempt, confirm_unused
            )
            logger.info(
                "sandbox_container_idle_stop sandbox=%s name=%s",
                sandbox_id,
                record.name,
            )
            return IdleStopOutcome.STOPPED
        except _StillUsedError:
            return IdleStopOutcome.BUSY
        except CacheLockLostError:
            # Another caller may use the sandbox now: keep the container.
            logger.warning("sandbox_container_stop_lock_lost sandbox=%s", sandbox_id)
            return IdleStopOutcome.LOCKED
        finally:
            _release(lock)

    def _instance_for_save(
        self,
        tenant_cache: CacheBackend,
        sandbox_id: UUID,
        record: ContainerRecord,
        lock: CacheLock,
    ) -> ContainerInstance | None:
        """The container's daemon for a stop's saves. A restarted daemon is
        initialized again first: its files survived. None when the
        container is gone or failed. Hold the container lock."""
        try:
            instance = self._probe(tenant_cache, sandbox_id, record)
        except (HostAgentError, SandboxDaemonError):
            instance = None
        if instance is not None:
            return instance
        found = self.runtime.inspect(record.name)
        if found is None or found.state is ContainerState.FAILED:
            return None
        record = self._moved(tenant_cache, sandbox_id, record, found) or record
        instance = self._initialize(
            tenant_cache,
            sandbox_id,
            record,
            time.monotonic() + self._start_timeout,
            lock,
        )
        if instance is None:
            raise HarnessSandboxError(f"the daemon of {record.name} does not answer")
        return instance

    def sweep(self, deadline: float) -> list[HarnessSandboxKey]:
        """Delete containers that no record names, after the grace time, and
        return the sandboxes whose containers are idle. Meters the run time
        of the running ones."""
        now = datetime.now(UTC)
        idle: list[HarnessSandboxKey] = []
        running: list[RunningSandbox] = []
        for found in self.runtime.list_containers(deadline):
            if time.monotonic() >= deadline:
                break
            record = (
                None
                if found.tenant_id is None or found.sandbox_id is None
                else get_container_record(
                    get_cache_backend(tenant_id=found.tenant_id), found.sandbox_id
                )
            )
            if (
                record is not None
                and record.name == found.name
                and found.state is ContainerState.RUNNING
                and found.tenant_id is not None
                and found.sandbox_id is not None
            ):
                mark_container_seen(found.tenant_id, found.sandbox_id)
                # Not metered until the process runs: a pod waits for
                # scheduling and its image after it is created.
                if found.started_at is not None:
                    running.append(
                        RunningSandbox(
                            tenant_id=found.tenant_id,
                            instance_key=f"{found.name}/{found.created_at.timestamp()}",
                            started_at=found.started_at,
                        )
                    )
            if record is None or record.name != found.name:
                if (now - found.created_at).total_seconds() < self._orphan_grace:
                    continue
                logger.info("sandbox_container_orphan name=%s", found.name)
                try:
                    self.runtime.delete(found.name)
                except Exception:
                    logger.warning(
                        "sandbox_container_orphan_delete_failed name=%s",
                        found.name,
                        exc_info=True,
                    )
                continue
            if (
                found.tenant_id is not None
                and found.sandbox_id is not None
                and self._idle(found.tenant_id, found.sandbox_id, record)
            ):
                idle.append(
                    HarnessSandboxKey(
                        tenant_id=found.tenant_id, sandbox_id=found.sandbox_id
                    )
                )
        meter_running_sandboxes(HarnessBackend.CONTAINER, running, now)
        return idle


def _confirm_held(lock: CacheLock) -> None:
    """Raises when the lock was lost: no later write."""
    if not lock.owned():
        raise CacheLockLostError("sandbox container lock lost")


def _release(lock: CacheLock) -> None:
    try:
        lock.release()
    except CacheLockLostError:
        logger.warning("sandbox_container_lock_lost_before_release")


def _renew_lock(lock: CacheLock, seconds: float) -> None:
    _confirm_held(lock)
    lock.extend(seconds)
