"""The backend of each harness sandbox when Firecracker and the container
backend are both on (`SANDBOX_RUNTIME=auto` on Kubernetes with
`SANDBOX_CONTAINER_HARNESS=true`).

A sandbox stays on its backend while it runs there: a container record
keeps it on the container backend, and a Firecracker placement keeps it on
Firecracker while the placement's own node is registered and reports. A
sandbox that runs on neither starts on Firecracker when a live node serves
the template and accepts new VMs (not draining), else on the container
backend. A tenant limited to containers (`tenant_mode`) always starts on
the container backend. A short choice mark (`set_if_absent`; one per placement that a
start replaces) makes concurrent calls agree. Errors of the chosen backend, such as a
Firecracker capacity error, reach the caller: there is no fallback to the
other backend. Sessions come back from their saves on either backend.
"""

import time
from collections.abc import (
    Callable,
    Generator,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from typing import IO
from uuid import UUID

from pydantic import JsonValue

from onyx.cache.factory import get_cache_backend, get_shared_cache_backend
from onyx.cache.interface import CacheBackend
from onyx.configs.sandbox_configs import SANDBOX_HARNESS_START_TIMEOUT_SECONDS
from onyx.microvm.models import FileListing, HarnessBackend
from onyx.microvm.placement import forget_placement
from onyx.microvm.registry import (
    SandboxPlacement,
    get_registered_node,
    get_sandbox_placement,
    node_reports_stopped,
)
from onyx.server.features.sandbox.container.state import get_container_record
from onyx.server.features.sandbox.harness_base import (
    BrowserStream,
    CommandHold,
    HarnessSandbox,
    SessionFiles,
)
from onyx.server.features.sandbox.models import (
    ExecEvent,
    FileSet,
    HarnessSandboxKey,
    HarnessSandboxRef,
    HookCommandResult,
    RenderedPreview,
    RenderFileBytes,
    RenderSessionFile,
    SandboxPathInfo,
)
from onyx.server.features.sandbox.tenant_mode import (
    TenantSandboxMode,
    tenant_sandbox_mode,
)

_CHOICE_PREFIX = "sandbox_harness:backend:"
# Longer than a start, so the calls of one start agree.
CHOICE_SECONDS = int(SANDBOX_HARNESS_START_TIMEOUT_SECONDS) + 60


def running_backend(tenant_id: str, sandbox_id: UUID) -> HarnessBackend | None:
    """The backend that has a record of the sandbox, without a choice."""
    tenant_cache = get_cache_backend(tenant_id=tenant_id)
    if get_container_record(tenant_cache, sandbox_id) is not None:
        return HarnessBackend.CONTAINER
    if get_sandbox_placement(tenant_cache, sandbox_id) is not None:
        return HarnessBackend.FIRECRACKER
    return None


def choose_backend(
    tenant_id: str,
    sandbox_id: UUID,
    *,
    firecracker_available: Callable[[], bool],
    firecracker_allowed: bool = True,
) -> HarnessBackend:
    """`firecracker_allowed` False (the tenant's mode) makes a new choice the
    container backend. An existing choice stays until it expires: a start
    that passed the mode check before a switch may still own it."""
    tenant_cache = get_cache_backend(tenant_id=tenant_id)
    if get_container_record(tenant_cache, sandbox_id) is not None:
        return HarnessBackend.CONTAINER
    placement = get_sandbox_placement(tenant_cache, sandbox_id)
    if placement is None:
        key = _CHOICE_PREFIX + str(sandbox_id)
    else:
        # A mark per placement: a start that replaces this VM never meets the
        # mark of an earlier start, and no call deletes another's mark.
        attempt, generation = placement.fence()
        key = f"{_CHOICE_PREFIX}{sandbox_id}:{placement.node_id}:{attempt}:{generation}"
        if _placed_node_is_up(placement):
            # Only a call that saw the node down writes this mark.
            return _read_choice(tenant_cache, key) or HarnessBackend.FIRECRACKER
    pick = (
        HarnessBackend.FIRECRACKER
        if firecracker_allowed and firecracker_available()
        else HarnessBackend.CONTAINER
    )
    if not tenant_cache.set_if_absent(key, pick.value, ex=CHOICE_SECONDS):
        pick = _read_choice(tenant_cache, key) or pick
    if placement is not None and pick is HarnessBackend.CONTAINER:
        # First the choice under the sandbox's plain key, which calls read
        # once the placement is gone; it replaces an older start's choice.
        keep_container_choice(tenant_cache, sandbox_id)
        # Then the placement: a VM on the down node must not come back as
        # this sandbox's. With no placement the node report stops it as an
        # orphan, and it never saves its sessions over the container's.
        forget_placement(
            get_shared_cache_backend(),
            tenant_cache,
            tenant_id=tenant_id,
            sandbox_id=sandbox_id,
            node_id=placement.node_id,
            attempt=placement.attempt,
            generation=placement.generation,
        )
    return pick


def keep_container_choice(tenant_cache: CacheBackend, sandbox_id: UUID) -> None:
    """Calls stay on the container backend while a start there replaces the
    container: between the two records nothing else names the backend."""
    tenant_cache.set(
        _CHOICE_PREFIX + str(sandbox_id),
        HarnessBackend.CONTAINER.value,
        ex=CHOICE_SECONDS,
    )


def _read_choice(tenant_cache: CacheBackend, key: str) -> HarnessBackend | None:
    raw = tenant_cache.get(key)
    if raw is None:
        return None
    try:
        return HarnessBackend(raw.decode())
    except ValueError:
        return None


def _placed_node_is_up(placement: SandboxPlacement) -> bool:
    """Whether the placement's node may still run the VM: registered and
    reporting. A failed read keeps the sandbox on Firecracker, so a cache
    error never moves a running sandbox."""
    try:
        shared_cache = get_shared_cache_backend()
        if get_registered_node(shared_cache, placement.node_id) is None:
            return False
        return not node_reports_stopped(
            shared_cache, placement.node_id, int(time.time())
        )
    except Exception:
        return True


class SelectingHarnessSandbox(HarnessSandbox):
    """Sends each call to the backend of its sandbox."""

    def __init__(
        self,
        *,
        firecracker: HarnessSandbox,
        container: HarnessSandbox,
        firecracker_available: Callable[[], bool],
    ) -> None:
        self._backends: dict[HarnessBackend, HarnessSandbox] = {
            HarnessBackend.FIRECRACKER: firecracker,
            HarnessBackend.CONTAINER: container,
        }
        self._firecracker_available = firecracker_available

    def backend_for(self, sandbox: HarnessSandboxKey) -> HarnessSandbox:
        """The backend for a call that can start the sandbox."""
        return self._backends[
            choose_backend(
                sandbox.tenant_id,
                sandbox.sandbox_id,
                firecracker_available=self._firecracker_available,
                firecracker_allowed=tenant_sandbox_mode(sandbox.tenant_id)
                is not TenantSandboxMode.CONTAINER,
            )
        ]

    def _running(self, tenant_id: str, sandbox_id: UUID) -> HarnessSandbox:
        """The backend for a call that never starts the sandbox. Without a
        running sandbox either one answers: the activity marks are shared."""
        backend = running_backend(tenant_id, sandbox_id)
        return self._backends[backend or HarnessBackend.CONTAINER]

    def ensure_running(self, ref: HarnessSandboxRef) -> None:
        self.backend_for(ref).ensure_running(ref)

    def install_skill(
        self, ref: HarnessSandboxRef, name: str, version: str, files: FileSet
    ) -> bool:
        return self.backend_for(ref).install_skill(ref, name, version, files)

    def run_hook_command(
        self,
        ref: HarnessSandboxRef,
        command: str,
        *,
        stdin: bytes,
        env: Mapping[str, str],
        timeout_seconds: float,
        max_output_bytes: int,
    ) -> HookCommandResult:
        return self.backend_for(ref).run_hook_command(
            ref,
            command,
            stdin=stdin,
            env=env,
            timeout_seconds=timeout_seconds,
            max_output_bytes=max_output_bytes,
        )

    def exec_command(
        self,
        ref: HarnessSandboxRef,
        cmd: str,
        *,
        workdir: str | None = None,
        yield_time_ms: int | None = None,
        hold: CommandHold | None = None,
        agent_id: int | None = None,
    ) -> Generator[ExecEvent]:
        return self.backend_for(ref).exec_command(
            ref,
            cmd,
            workdir=workdir,
            yield_time_ms=yield_time_ms,
            hold=hold,
            agent_id=agent_id,
        )

    def write_stdin(
        self,
        ref: HarnessSandboxRef,
        exec_session_id: str,
        chars: str = "",
        *,
        yield_time_ms: int | None = None,
        hold: CommandHold | None = None,
        agent_id: int | None = None,
    ) -> Generator[ExecEvent]:
        return self.backend_for(ref).write_stdin(
            ref,
            exec_session_id,
            chars,
            yield_time_ms=yield_time_ms,
            hold=hold,
            agent_id=agent_id,
        )

    def read_file(self, ref: HarnessSandboxRef, path: str, *, max_bytes: int) -> bytes:
        return self.backend_for(ref).read_file(ref, path, max_bytes=max_bytes)

    def stream_file(
        self, ref: HarnessSandboxRef, path: str, *, max_bytes: int
    ) -> Iterator[bytes]:
        return self.backend_for(ref).stream_file(ref, path, max_bytes=max_bytes)

    def write_file(
        self,
        ref: HarnessSandboxRef,
        path: str,
        data: bytes | IO[bytes] | list[bytes],
        *,
        mode: int = 0o644,
        timeout_seconds: float | None = None,
    ) -> None:
        self.backend_for(ref).write_file(
            ref, path, data, mode=mode, timeout_seconds=timeout_seconds
        )

    def delete_listed_files(
        self,
        ref: HarnessSandboxRef,
        directory: str,
        select: Callable[[FileListing], Iterable[str]],
        *,
        max_entries: int,
    ) -> None:
        self.backend_for(ref).delete_listed_files(
            ref, directory, select, max_entries=max_entries
        )

    def stat_files(
        self, ref: HarnessSandboxRef, paths: Sequence[str]
    ) -> list[SandboxPathInfo]:
        return self.backend_for(ref).stat_files(ref, paths)

    def delete_file(
        self, ref: HarnessSandboxRef, path: str, *, recursive: bool = False
    ) -> bool:
        return self.backend_for(ref).delete_file(ref, path, recursive=recursive)

    def session_files(self, ref: HarnessSandboxRef) -> SessionFiles:
        return self.backend_for(ref).session_files(ref)

    def render_preview(
        self,
        source: RenderSessionFile | RenderFileBytes,
        *,
        first_page: bool,
        budget_seconds: float,
    ) -> RenderedPreview | None:
        sandbox: HarnessSandboxKey = (
            source.ref if isinstance(source, RenderSessionFile) else source.sandbox
        )
        return self.backend_for(sandbox).render_preview(
            source, first_page=first_page, budget_seconds=budget_seconds
        )

    def browser_call(
        self,
        ref: HarnessSandboxRef,
        method: str,
        params: dict[str, JsonValue],
        *,
        timeout_seconds: float,
        upload_paths: list[str] | None = None,
    ) -> dict[str, JsonValue]:
        return self.backend_for(ref).browser_call(
            ref,
            method,
            params,
            timeout_seconds=timeout_seconds,
            upload_paths=upload_paths,
        )

    def browser_stage_upload(
        self, ref: HarnessSandboxRef, paths: list[str], *, timeout_seconds: float
    ) -> list[str]:
        return self.backend_for(ref).browser_stage_upload(
            ref, paths, timeout_seconds=timeout_seconds
        )

    async def open_browser_stream(self, ref: HarnessSandboxRef) -> BrowserStream:
        return await self.backend_for(ref).open_browser_stream(ref)

    # Activity: never starts the sandbox

    def touch(self, ref: HarnessSandboxRef) -> None:
        self._running(ref.tenant_id, ref.sandbox_id).touch(ref)

    def begin_turn(self, ref: HarnessSandboxRef) -> None:
        self._running(ref.tenant_id, ref.sandbox_id).begin_turn(ref)

    def end_turn(self, ref: HarnessSandboxRef) -> None:
        self._running(ref.tenant_id, ref.sandbox_id).end_turn(ref)

    def set_approval_parked(self, ref: HarnessSandboxRef, parked: bool) -> None:
        self._running(ref.tenant_id, ref.sandbox_id).set_approval_parked(ref, parked)

    def is_busy(self, *, tenant_id: str, sandbox_id: UUID) -> bool:
        return self._running(tenant_id, sandbox_id).is_busy(
            tenant_id=tenant_id, sandbox_id=sandbox_id
        )

    def browser_running(self, ref: HarnessSandboxRef) -> bool:
        return self._running(ref.tenant_id, ref.sandbox_id).browser_running(ref)

    def renew_browser_view(self, ref: HarnessSandboxRef) -> None:
        self._running(ref.tenant_id, ref.sandbox_id).renew_browser_view(ref)

    def clear_browser_data(self, ref: HarnessSandboxRef) -> None:
        self._running(ref.tenant_id, ref.sandbox_id).clear_browser_data(ref)

    # Purge: on both backends, since the sandbox may have run on either.
    # Without a running sandbox the container backend goes first: it deletes
    # saves through the file store even when the store cannot sign URLs.

    def _purge_order(self, tenant_id: str, sandbox_id: UUID) -> list[HarnessSandbox]:
        """The backend that runs the sandbox first: it deletes the live
        session directories and cancels commands before the shared records
        go. The other one then finds no records left."""
        first = running_backend(tenant_id, sandbox_id) or HarnessBackend.CONTAINER
        second = (
            HarnessBackend.FIRECRACKER
            if first is HarnessBackend.CONTAINER
            else HarnessBackend.CONTAINER
        )
        return [self._backends[first], self._backends[second]]

    def purge_session(
        self,
        *,
        tenant_id: str,
        sandbox_id: UUID,
        session_id: UUID,
        retention: bool = False,
    ) -> None:
        errors: list[Exception] = []
        for backend in self._purge_order(tenant_id, sandbox_id):
            try:
                backend.purge_session(
                    tenant_id=tenant_id,
                    sandbox_id=sandbox_id,
                    session_id=session_id,
                    retention=retention,
                )
            except Exception as e:
                errors.append(e)
        if errors:
            raise errors[0]

    def purge_sandbox(
        self,
        *,
        tenant_id: str,
        sandbox_id: UUID,
        session_ids: list[UUID] | None = None,
    ) -> None:
        errors: list[Exception] = []
        for backend in self._purge_order(tenant_id, sandbox_id):
            try:
                backend.purge_sandbox(
                    tenant_id=tenant_id, sandbox_id=sandbox_id, session_ids=session_ids
                )
            except Exception as e:
                errors.append(e)
        if errors:
            raise errors[0]
