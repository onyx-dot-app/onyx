"""Firecracker implementation of `HarnessSandbox` (`SANDBOX_RUNTIME=firecracker`).

One VM per user sandbox, placed on a host agent node. The shared guest
daemon logic is `DaemonHarnessSandbox`; this module adds the Firecracker
hooks. Each call wakes the VM if needed (placement + wake in `onyx.microvm`)
and runs the guest daemon Init only when the daemon is not initialized. A
session's first use on a VM instance restores its last save through the node
agent (`AgentSessionTransfer`). Exec sessions live in durable cache records
(`harness_state`), so any API pod can serve `write_stdin`. `purge_session`
and `purge_sandbox` delete what a session or a user's sandbox keeps (Onyx
delete hooks call them through `purge`). The browser calls reach the VM's
browser service through the agent's Dial; its profile is the session named
by the sandbox ID.
"""

import asyncio
import random
import time
from collections import deque
from contextlib import AbstractContextManager, nullcontext
from uuid import UUID

import grpc
import grpc.aio
from pydantic import JsonValue, ValidationError

from onyx.cache.factory import get_cache_backend, get_shared_cache_backend
from onyx.cache.interface import CacheBackend
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.llm.cancellation import check_cancelled, current_cancellation
from onyx.microvm.agent_client import (
    AsyncDialStream,
    HostAgentClientFactory,
    HostAgentError,
    HostAgentErrorReason,
    MtlsHostAgentClientFactory,
    open_dial_stream,
)
from onyx.microvm.browser_protocol import (
    BROWSER_SERVICE_PORT,
    BrowserCallResponse,
    BrowserFrame,
    BrowserFramingError,
    FrameDecoder,
    call_hello,
    encode_frame,
    parse_json_frame,
)
from onyx.microvm.configs import SANDBOX_FC_TURN_END_SAVE_INTERVAL_SECONDS
from onyx.microvm.daemon_client import SandboxDaemonClient
from onyx.microvm.lifecycle import (
    NoCheckpointSupport,
    SandboxActivityProbe,
    SandboxCheckpointer,
    SandboxVmUnusableError,
    UnknownActivity,
    VmStopOutcome,
    evict_idle_sandbox_vm,
    initialize_sandbox_vm,
    sandbox_daemon,
    wake_sandbox_vm,
)
from onyx.microvm.models import HarnessBackend, PlacedVm, VmInstance, VmRequest
from onyx.microvm.placement import find_vm, forget_placement, sandbox_placement_lock
from onyx.microvm.registry import (
    clear_sandbox_daemon_key,
    clear_sandbox_reservation,
    get_live_node,
    get_registered_node,
    get_sandbox_daemon_key,
    get_sandbox_placement,
    get_sandbox_reservation,
    is_node_draining,
    touch_sandbox_placement,
)
from onyx.server.features.sandbox import fair_use
from onyx.server.features.sandbox.daemon_harness import (
    DaemonHarnessSandbox,
    RunningInstance,
)
from onyx.server.features.sandbox.firecracker.harness_state import (
    get_session_save,
    last_attempt,
    mark_session_on_instance,
    note_wanted,
    record_attempt,
)
from onyx.server.features.sandbox.firecracker.session_saves import (
    AgentSessionTransfer,
    BackgroundIdleStop,
    SessionArchiveStore,
    SessionSaveCheckpointer,
    SessionTransfer,
)
from onyx.server.features.sandbox.harness_base import (
    EXEC_DEFAULT_ENV,
    BrowserStream,
    HarnessSandboxError,
)
from onyx.server.features.sandbox.models import (
    HarnessSandboxKey,
    HarnessSandboxRef,
    SandboxProvisionContentionError,
)
from onyx.utils.logger import setup_logger

logger = setup_logger()

# A wake retries a full node (a node takes a few Creates at a time) or a
# concurrent placement for this long, with backoff and jitter.
WAKE_RETRY_SECONDS = 10.0
# One Init per VM instance across API pods: a second Init resets egress
# connections that a command of the first may already use.
_INIT_LOCK_PREFIX = "sandbox_fc_harness_init:"
_INIT_LOCK_SECONDS = 30.0


class PlacedInstance(RunningInstance):
    """A running VM: its placement and the daemon through its node agent."""

    def __init__(self, placed: PlacedVm, daemon: SandboxDaemonClient) -> None:
        super().__init__(
            daemon=daemon, attempt=placed.vm.attempt, generation=placed.vm.generation
        )
        self.placed = placed


# The guest's egress relay to the host's vsock egress port. The root drive
# fixes it (deployment/craft-runtime/check-rootfs.sh checks the image's
# HTTP_PROXY), so it is a constant and not a setting.
GUEST_EGRESS_PROXY_ADDRESS = "127.0.0.1:3128"


class FirecrackerHarnessSandbox(
    DaemonHarnessSandbox[PlacedInstance], SandboxActivityProbe
):
    def __init__(
        self,
        *,
        template: str,
        client_factory: HostAgentClientFactory | None = None,
        archive_store: SessionArchiveStore | None = None,
        turn_end_save_interval_seconds: int = SANDBOX_FC_TURN_END_SAVE_INTERVAL_SECONDS,
    ) -> None:
        if not template:
            raise ValueError("FirecrackerHarnessSandbox needs a template image tag")
        super().__init__(
            archive_store=archive_store,
            turn_end_save_interval_seconds=turn_end_save_interval_seconds,
        )
        self._template = template
        self._client_factory = client_factory or MtlsHostAgentClientFactory()
        # None: no session saves, so the idle evictor keeps every VM.
        self._archive_store = archive_store
        self.idle_stop = BackgroundIdleStop(self._stop_if_idle)

    def _instance(self, sandbox: HarnessSandboxKey) -> PlacedInstance:
        return self._placed_instance(self._place(sandbox))

    def _instance_for_browser(self, ref: HarnessSandboxRef) -> PlacedInstance:
        return self._placed_instance(self._place(ref, prefer_browser=True))

    def _placed_instance(self, placed: PlacedVm) -> PlacedInstance:
        return PlacedInstance(placed, sandbox_daemon(self._client_factory, placed))

    def _instance_if_running(
        self, tenant_cache: CacheBackend, sandbox_id: UUID
    ) -> PlacedInstance | None:
        placed = self._placed_if_running(tenant_cache, sandbox_id)
        return None if placed is None else self._placed_instance(placed)

    def _transfer(self, instance: PlacedInstance) -> SessionTransfer | None:
        if self._archive_store is None:
            return None
        placed = instance.placed
        return AgentSessionTransfer(
            self._client_factory.client(placed.node.address),
            self._archive_store,
            VmInstance(
                sandbox_id=placed.vm.sandbox_id,
                attempt=placed.vm.attempt,
                generation=placed.vm.generation,
                sandboxd_key=placed.sandboxd_key,
            ),
        )

    def _mark_session_set_up(
        self,
        tenant_cache: CacheBackend,
        ref: HarnessSandboxRef,
        instance: PlacedInstance,
    ) -> None:
        with sandbox_placement_lock(tenant_cache, ref.sandbox_id, blocking=True):
            placement = get_sandbox_placement(tenant_cache, ref.sandbox_id)
            if (
                placement is None
                or (placement.attempt, placement.generation) != instance.identity
            ):
                raise HarnessSandboxError(
                    "The sandbox stopped while this session was set up. "
                    "Run the call again."
                )
            mark_session_on_instance(
                tenant_cache, ref.sandbox_id, ref.session_id, instance.identity
            )

    def _forget_sandbox(self, tenant_cache: CacheBackend, sandbox_id: UUID) -> None:
        clear_sandbox_reservation(tenant_cache, sandbox_id)
        clear_sandbox_daemon_key(tenant_cache, sandbox_id)

    def _egress_proxy_address(self) -> str:
        return GUEST_EGRESS_PROXY_ADDRESS

    def _place(
        self, sandbox: HarnessSandboxKey, *, prefer_browser: bool = False
    ) -> PlacedVm:
        """The running, initialized VM. Init runs only when the daemon is not
        initialized: a new boot, a VM adopted from a reservation, or a VM that
        placement replaced after a crash."""
        shared_cache = get_shared_cache_backend()
        tenant_cache = get_cache_backend(tenant_id=sandbox.tenant_id)
        note_wanted(tenant_cache, sandbox.sandbox_id)
        request = VmRequest(
            tenant_id=sandbox.tenant_id,
            sandbox_id=sandbox.sandbox_id,
            attempt=1,
            template=self._template,
            prefer_browser=prefer_browser
            and get_sandbox_placement(tenant_cache, sandbox.sandbox_id) is None
            and get_session_save(tenant_cache, sandbox.sandbox_id) is None,
        )

        # A placement on a live node runs (or restarts) the counted VM;
        # anything else starts a new one, which the fair-use limits check.
        # Placement checks the tenant mode before every new VM.
        admission: AbstractContextManager[None] = nullcontext()
        if fair_use.SANDBOX_FAIR_USE_LIMITS_ENABLED and not self._placed_on_live_node(
            shared_cache, tenant_cache, sandbox.sandbox_id
        ):
            admission = fair_use.sandbox_start_admission(
                sandbox.tenant_id,
                sandbox.sandbox_id,
                backend=HarnessBackend.FIRECRACKER,
                # A kept reservation: a Create whose outcome is unknown.
                start_may_run=lambda: (
                    get_sandbox_reservation(tenant_cache, sandbox.sandbox_id)
                    is not None
                ),
            )
        with admission:
            return self._wake(shared_cache, tenant_cache, sandbox, request)

    @staticmethod
    def _placed_on_live_node(
        shared_cache: CacheBackend, tenant_cache: CacheBackend, sandbox_id: UUID
    ) -> bool:
        placement = get_sandbox_placement(tenant_cache, sandbox_id)
        return (
            placement is not None
            and get_live_node(shared_cache, placement.node_id, int(time.time()))
            is not None
        )

    def _wake(
        self,
        shared_cache: CacheBackend,
        tenant_cache: CacheBackend,
        sandbox: HarnessSandboxKey,
        request: VmRequest,
    ) -> PlacedVm:
        give_up_at = time.monotonic() + WAKE_RETRY_SECONDS
        delay = 0.25
        pause = 0.0
        last_error: Exception | None = None
        # The first attempt always runs.
        while last_error is None or time.monotonic() + pause < give_up_at:
            if last_error is not None:
                logger.info(
                    "sandbox_fc_wake_retry sandbox=%s pause=%.2f error=%s",
                    sandbox.sandbox_id,
                    pause,
                    last_error,
                )
                time.sleep(pause)
                delay = min(delay * 2, 2.0)
            # A stop deletes the placement record, and an agent never creates
            # a stopped attempt again: start past the last one.
            if get_sandbox_placement(tenant_cache, sandbox.sandbox_id) is None:
                floor = last_attempt(tenant_cache, sandbox.sandbox_id) + 1
                if request.attempt < floor:
                    request = request.model_copy(update={"attempt": floor})
            try:
                placed = wake_sandbox_vm(
                    shared_cache, tenant_cache, self._client_factory, request
                )
                if not self._initialized(placed):
                    self._initialize(tenant_cache, sandbox, placed)
                record_attempt(tenant_cache, sandbox.sandbox_id, placed.vm.attempt)
                return placed
            except (
                OnyxError,
                SandboxProvisionContentionError,
                SandboxVmUnusableError,
            ) as e:
                if isinstance(e, SandboxVmUnusableError):
                    request = request.model_copy(update={"attempt": e.attempt})
                elif (
                    isinstance(e, OnyxError)
                    and e.error_code is not OnyxErrorCode.SANDBOX_CAPACITY_UNAVAILABLE
                ):
                    raise
                last_error = e
                pause = random.uniform(delay / 2, delay)
        raise last_error

    def _initialized(self, placed: PlacedVm) -> bool:
        health = sandbox_daemon(self._client_factory, placed).health()
        return health.initialized and health.generation == placed.vm.generation

    def _initialize(
        self, tenant_cache: CacheBackend, sandbox: HarnessSandboxKey, placed: PlacedVm
    ) -> None:
        """Init under a lock per VM instance; a waiter checks Health again."""
        vm = placed.vm
        lock = tenant_cache.lock(
            f"{_INIT_LOCK_PREFIX}{vm.sandbox_id}:{vm.attempt}:{vm.generation}",
            timeout=_INIT_LOCK_SECONDS,
        )
        if not lock.acquire(blocking_timeout=_INIT_LOCK_SECONDS):
            raise SandboxProvisionContentionError(
                f"sandbox {vm.sandbox_id} is initializing on another API pod"
            )
        try:
            if self._initialized(placed):
                return
            initialize_sandbox_vm(
                get_shared_cache_backend(),
                tenant_cache,
                self._client_factory,
                placed,
                tenant_id=sandbox.tenant_id,
                # No secrets: the egress proxy injects them.
                env=dict(EXEC_DEFAULT_ENV),
                session_ids=[],
            )
        finally:
            if lock.owned():
                lock.release()

    def _placed_if_running(
        self, tenant_cache: CacheBackend, sandbox_id: UUID
    ) -> PlacedVm | None:
        """The placed VM when it runs, without starting one."""
        placement = get_sandbox_placement(tenant_cache, sandbox_id)
        if placement is None:
            return None
        node = get_registered_node(get_shared_cache_backend(), placement.node_id)
        if node is None:
            return None
        vms = self._client_factory.client(node.address).list_vms()
        vm = find_vm(vms, sandbox_id, placement.generation)
        if vm is None or vm.attempt != placement.attempt or not vm.state.is_live():
            return None
        key = get_sandbox_daemon_key(tenant_cache, sandbox_id, attempt=vm.attempt)
        if key is None:
            return None
        return PlacedVm(node=node, vm=vm, created=False, sandboxd_key=key)

    def touch(self, ref: HarnessSandboxRef) -> None:
        tenant_cache = get_cache_backend(tenant_id=ref.tenant_id)
        placement = get_sandbox_placement(tenant_cache, ref.sandbox_id)
        if placement is None:
            return
        touch_sandbox_placement(
            tenant_cache,
            ref.sandbox_id,
            node_id=placement.node_id,
            attempt=placement.attempt,
            generation=placement.generation,
            now=int(time.time()),
        )

    # Browser

    def browser_call(
        self,
        ref: HarnessSandboxRef,
        method: str,
        params: dict[str, JsonValue],
        *,
        timeout_seconds: float,
        upload_paths: list[str] | None = None,
    ) -> dict[str, JsonValue]:
        instance = self._browser_instance(ref)
        # The startup is outside the budget; the staging and the dial share it.
        deadline = time.monotonic() + timeout_seconds
        if upload_paths:
            # The dial below goes to this instance's generation only, so the
            # call never reaches a successor that lacks these copies.
            staged = self._stage_upload_on(
                instance, ref, upload_paths, timeout_seconds=timeout_seconds
            )
            params = {**params, "paths": list[JsonValue](staged)}
        placed = instance.placed
        check_cancelled()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise HarnessSandboxError(
                f"The browser did not answer within {timeout_seconds:.0f} seconds."
            )
        exchange = self._client_factory.client(placed.node.address).dial(
            sandbox_id=placed.vm.sandbox_id,
            generation=placed.vm.generation,
            guest_port=BROWSER_SERVICE_PORT,
            data=encode_frame(call_hello(str(ref.session_id), method, params)),
            timeout=remaining,
        )
        cancellation = current_cancellation()
        decoder = FrameDecoder()
        frames: list[BrowserFrame] = []
        try:
            with (
                nullcontext()
                if cancellation is None
                else cancellation.on_cancel(exchange.cancel)
            ):
                for chunk in exchange:
                    frames = decoder.feed(chunk)
                    if frames:
                        break
        except HostAgentError as e:
            check_cancelled()
            if e.code is grpc.StatusCode.DEADLINE_EXCEEDED:
                raise HarnessSandboxError(
                    f"The browser did not answer within {timeout_seconds:.0f} seconds."
                ) from e
            raise HarnessSandboxError(f"Could not reach the browser: {e}") from e
        except BrowserFramingError as e:
            raise HarnessSandboxError(f"The browser sent a bad answer: {e}") from e
        finally:
            # The service closes after its answer; this ends a call that the
            # loop left early.
            exchange.cancel()
        check_cancelled()
        if not frames:
            raise HarnessSandboxError(
                "The browser closed the connection without an answer."
            )
        try:
            response = BrowserCallResponse.model_validate(parse_json_frame(frames[0]))
        except (BrowserFramingError, ValidationError) as e:
            raise HarnessSandboxError(f"The browser sent a bad answer: {e}") from e
        if not response.ok:
            raise HarnessSandboxError(
                response.error.message if response.error else "The browser call failed."
            )
        return response.result or {}

    async def open_browser_stream(self, ref: HarnessSandboxRef) -> BrowserStream:
        placed = (await asyncio.to_thread(self._browser_instance, ref)).placed
        channel = self._client_factory.aio_channel(placed.node.address)
        try:
            dial = await open_dial_stream(
                channel,
                sandbox_id=placed.vm.sandbox_id,
                generation=placed.vm.generation,
                guest_port=BROWSER_SERVICE_PORT,
            )
        except BaseException:
            await channel.close()
            raise
        return _DialBrowserStream(channel, dial)

    def _clear_profile(
        self, tenant_cache: CacheBackend, ref: HarnessSandboxRef
    ) -> None:
        shared_cache = get_shared_cache_backend()
        placement = get_sandbox_placement(tenant_cache, ref.sandbox_id)
        if (
            placement is not None
            and get_registered_node(shared_cache, placement.node_id) is None
        ):
            # Its VM cannot be cleared, and could serve again if the node
            # comes back: the next wake starts a new VM.
            forget_placement(
                shared_cache,
                tenant_cache,
                tenant_id=ref.tenant_id,
                sandbox_id=ref.sandbox_id,
                node_id=placement.node_id,
                attempt=placement.attempt,
                generation=placement.generation,
            )
        super()._clear_profile(tenant_cache, ref)

    def eviction_policy(self) -> tuple[SandboxCheckpointer, SandboxActivityProbe]:
        """The node-report idle evictor's save and busy checks."""
        if self._archive_store is None:
            return NoCheckpointSupport(), UnknownActivity()
        return self.idle_stop, self

    def session_checkpointer(self) -> SessionSaveCheckpointer | None:
        if self._archive_store is None:
            return None
        return SessionSaveCheckpointer(self._archive_store, self._client_factory, self)

    def _stop_if_idle(self, tenant_id: str, sandbox_id: UUID) -> VmStopOutcome:
        """Save every session, then stop the VM, while it is still idle and
        not busy (a queued stop can run late)."""
        checkpointer = self.session_checkpointer()
        if checkpointer is None:
            return VmStopOutcome.KEPT_NO_CHECKPOINT
        tenant_cache = get_cache_backend(tenant_id=tenant_id)
        placement = get_sandbox_placement(tenant_cache, sandbox_id)
        if placement is None:
            return VmStopOutcome.NOT_PLACED
        shared_cache = get_shared_cache_backend()
        return evict_idle_sandbox_vm(
            shared_cache,
            tenant_cache,
            self._client_factory,
            checkpointer,
            self,
            tenant_id=tenant_id,
            sandbox_id=sandbox_id,
            last_active=placement.last_active,
            now=int(time.time()),
            draining=is_node_draining(shared_cache, placement.node_id),
        )

    def _stop(
        self, tenant_id: str, tenant_cache: CacheBackend, sandbox_id: UUID
    ) -> None:
        try:
            with sandbox_placement_lock(tenant_cache, sandbox_id, blocking=True):
                self._stop_and_forget(tenant_id, tenant_cache, sandbox_id)
        except SandboxProvisionContentionError:
            # A purge does not wait for a stuck lock holder. A placement that
            # ends after this can leave a VM; the purge mark keeps it unsaved.
            logger.warning("sandbox_fc_purge_without_lock sandbox=%s", sandbox_id)
            self._stop_and_forget(tenant_id, tenant_cache, sandbox_id)

    def _stop_and_forget(
        self, tenant_id: str, tenant_cache: CacheBackend, sandbox_id: UUID
    ) -> None:
        """Stop the placed VM, and clear its record even when the Stop fails
        (the node report then stops the VM as an orphan)."""
        shared_cache = get_shared_cache_backend()
        placement = get_sandbox_placement(tenant_cache, sandbox_id)
        if placement is None:
            return
        try:
            node = get_registered_node(shared_cache, placement.node_id)
            if node is not None:
                try:
                    self._client_factory.client(node.address).stop(
                        sandbox_id=str(sandbox_id),
                        attempt=placement.attempt,
                        generation=placement.generation,
                    )
                except HostAgentError as e:
                    if e.reason not in (
                        HostAgentErrorReason.SANDBOX_NOT_FOUND,
                        HostAgentErrorReason.INSTANCE_MISMATCH,
                    ):
                        raise
        finally:
            forget_placement(
                shared_cache,
                tenant_cache,
                tenant_id=tenant_id,
                sandbox_id=sandbox_id,
                node_id=placement.node_id,
                attempt=placement.attempt,
                generation=placement.generation,
            )


class _DialBrowserStream(BrowserStream):
    """A live view over one Dial stream on its own aio channel."""

    def __init__(self, channel: grpc.aio.Channel, dial: AsyncDialStream) -> None:
        self._channel = channel
        self._dial = dial
        self._decoder = FrameDecoder()
        self._frames: deque[BrowserFrame] = deque()

    async def send(self, frame: BrowserFrame) -> None:
        await self._dial.write(encode_frame(frame))

    async def receive(self) -> BrowserFrame | None:
        while not self._frames:
            data = await self._dial.read()
            if data is None:
                if self._decoder.pending_bytes:
                    raise BrowserFramingError("the browser closed inside a message")
                return None
            self._frames.extend(self._decoder.feed(data))
        return self._frames.popleft()

    async def aclose(self) -> None:
        self._dial.cancel()
        await self._channel.close()
