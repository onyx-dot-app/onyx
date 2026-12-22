"""Data models of the Firecracker runtime (`SANDBOX_RUNTIME=firecracker`)."""

import re
from datetime import datetime, timezone
from enum import Enum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr

from onyx.configs.sandbox_configs import SandboxRuntime


class HostAgentErrorReason(str, Enum):
    """`ErrorReason` names from hostagent.proto."""

    INVALID_ARGUMENT = "INVALID_ARGUMENT"
    TEMPLATE_MISSING = "TEMPLATE_MISSING"
    TEMPLATE_SHAPE_MISMATCH = "TEMPLATE_SHAPE_MISMATCH"
    TEMPLATE_INCOMPATIBLE = "TEMPLATE_INCOMPATIBLE"
    SCRATCH_TOO_SMALL = "SCRATCH_TOO_SMALL"
    SCRATCH_TOO_LARGE = "SCRATCH_TOO_LARGE"
    CAPACITY_MEMORY = "CAPACITY_MEMORY"
    CAPACITY_DISK = "CAPACITY_DISK"
    CAPACITY_VM_SLOTS = "CAPACITY_VM_SLOTS"
    ATTEMPT_CONFLICT = "ATTEMPT_CONFLICT"
    STALE_ATTEMPT = "STALE_ATTEMPT"
    SANDBOX_NOT_FOUND = "SANDBOX_NOT_FOUND"
    INSTANCE_MISMATCH = "INSTANCE_MISMATCH"
    VMM_FAILED = "VMM_FAILED"
    INTERNAL = "INTERNAL"
    SANDBOX_IN_DOUBT = "SANDBOX_IN_DOUBT"
    PORT_NOT_ALLOWED = "PORT_NOT_ALLOWED"
    GUEST_UNREACHABLE = "GUEST_UNREACHABLE"
    VM_NOT_RUNNING = "VM_NOT_RUNNING"
    DIAL_LIMIT = "DIAL_LIMIT"
    METHOD_NOT_ALLOWED = "METHOD_NOT_ALLOWED"
    GUEST_KEY_REJECTED = "GUEST_KEY_REJECTED"
    MANAGED_IMAGE_MISSING = "MANAGED_IMAGE_MISSING"
    MANAGED_BUNDLE_INVALID = "MANAGED_BUNDLE_INVALID"
    MANAGED_SWAP_UNSUPPORTED = "MANAGED_SWAP_UNSUPPORTED"
    MANAGED_SLOT_BUSY = "MANAGED_SLOT_BUSY"
    MANAGED_MOUNT_FAILED = "MANAGED_MOUNT_FAILED"
    NODE_DRAINING = "NODE_DRAINING"
    EGRESS_CA_UNAVAILABLE = "EGRESS_CA_UNAVAILABLE"
    CAPTURE_NOT_FOUND = "CAPTURE_NOT_FOUND"
    CAPTURE_TOO_LARGE = "CAPTURE_TOO_LARGE"
    TRANSFER_FAILED = "TRANSFER_FAILED"
    ARCHIVE_MISMATCH = "ARCHIVE_MISMATCH"


class RegisteredNode(BaseModel):
    model_config = ConfigDict(frozen=True)

    node_id: str
    address: str


class IndexedPlacement(BaseModel):
    model_config = ConfigDict(frozen=True)

    tenant_id: str
    sandbox_id: UUID


class VmState(str, Enum):
    UNSPECIFIED = "UNSPECIFIED"
    STARTING = "STARTING"
    RUNNING = "RUNNING"
    EXITED = "EXITED"

    def is_live(self) -> bool:
        """The VM holds resources (and its session files) on the node."""
        return self in (VmState.STARTING, VmState.RUNNING)


class AgentVm(BaseModel):
    model_config = ConfigDict(frozen=True)

    sandbox_id: str
    attempt: int
    generation: int
    template: str
    vcpus: int
    mem_mib: int
    scratch_gib: int
    state: VmState
    pid: int
    tenant_id: str
    started_at: datetime | None


class TemplateInfo(BaseModel):
    model_config = ConfigDict(frozen=True)

    version: str
    vcpus: int
    mem_mib: int
    scratch_gib: int
    guest_kernel: str
    firecracker_version: str
    # Managed mounts the template's VMs can swap. Empty from an agent that
    # predates named mounts (it swaps only skills).
    managed_mounts: list[str] = Field(default_factory=list)
    # False: the template key does not fit this node; Create refuses it.
    compatible: bool = True
    built_at: datetime | None = None


_IMAGE_TAG_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")
_KEY_HASH = re.compile(r"[0-9a-f]{12}")
# microvm/internal/tplbuild BrowserPrefix.
BROWSER_TEMPLATE_PREFIX = "browser."


def is_browser_template(version: str) -> bool:
    """A blank-Chrome companion keeps the profile under /run until the
    browser stops."""
    return version.startswith(BROWSER_TEMPLATE_PREFIX)


def template_tag(image_tag: str) -> str:
    """The tag part of a template version "<image tag>-<key hash[:12]>"
    (microvm/internal/tplbuild Name)."""
    tag = _IMAGE_TAG_UNSAFE.sub("-", image_tag).strip("-._")
    return (tag or "img")[:40]


class NodeInfo(BaseModel):
    model_config = ConfigDict(frozen=True)

    mem_total_mib: int
    mem_available_mib: int
    vm_count: int
    templates: list[TemplateInfo]
    cpu_model: str
    firecracker_version: str
    host_kernel: str
    agent_version: str
    disk_free_mib: int
    # The agent's VM cap (--max-vms; 0 is no cap) and what it counts.
    max_vms: int = 0
    vm_slots_used: int = 0
    draining: bool = False
    # The agent runs with --browser-template. An older agent can still list
    # cached companions; it never sets this.
    browser_template: bool = False

    def browser_companion(self, standard: TemplateInfo) -> TemplateInfo:
        """Only use the companion of this exact build and VM shape."""
        _, separator, suffix = standard.version.rpartition("-")
        if self.browser_template and separator and _KEY_HASH.fullmatch(suffix):
            for candidate in self.templates:
                if (
                    candidate.version == f"{BROWSER_TEMPLATE_PREFIX}{suffix}"
                    and candidate.compatible
                    and candidate.vcpus == standard.vcpus
                    and candidate.mem_mib == standard.mem_mib
                    and candidate.scratch_gib == standard.scratch_gib
                ):
                    return candidate
        return standard

    def template(self, version: str) -> TemplateInfo | None:
        """The template with this exact version, else the newest compatible
        template built from the source image tag `version`. The version
        suffix hashes node facts (kernel, CPU, egress CA), so it differs
        per node."""
        exact = next((t for t in self.templates if t.version == version), None)
        if exact is not None:
            return exact
        prefix = template_tag(version) + "-"
        built = [
            t
            for t in self.templates
            if t.compatible
            and t.version.startswith(prefix)
            and _KEY_HASH.fullmatch(t.version[len(prefix) :])
        ]
        if not built:
            return None
        oldest = datetime.min.replace(tzinfo=timezone.utc)
        return max(built, key=lambda t: t.built_at or oldest)


class CreateResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    vm: AgentVm
    created: bool


class DaemonHealth(BaseModel):
    model_config = ConfigDict(frozen=True)

    initialized: bool
    key_set: bool
    version: str
    generation: int
    sandbox_id: str
    running_executions: int
    # The protocol of the image's browser service, known before a start; 0
    # for a daemon without a browser or older than the field.
    browser_service_protocol: int = 0


class DaemonInitResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    version: str
    clock_step_seconds: float
    entropy_credited: bool
    attached: bool
    relay_reset: bool


class VmRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    tenant_id: str
    sandbox_id: UUID
    # The lowest attempt that may serve the request: a running VM of an older
    # attempt is a conflict, and a new VM starts at this attempt or later.
    attempt: int
    # Template version; vcpus and mem_mib come from the node's template.
    template: str
    # Sparse growth keeps the template small. None uses the template's size.
    scratch_gib: int | None = 32
    prefer_browser: bool = False


class PlacedVm(BaseModel):
    model_config = ConfigDict(frozen=True)

    node: RegisteredNode
    vm: AgentVm
    # False when the VM existed before this call.
    created: bool
    # The guest daemon key of vm.attempt (x-sandboxd-key). Never log it.
    sandboxd_key: SecretStr


class NodeRefusal(BaseModel):
    model_config = ConfigDict(frozen=True)

    node_id: str
    reason: str
    detail: str


class ReconcileReport(BaseModel):
    # Steps that raised; the pass logged them and went on.
    failed: list[str] = Field(default_factory=list)
    adopted: list[str] = Field(default_factory=list)
    cleared: list[str] = Field(default_factory=list)
    orphans_marked: list[str] = Field(default_factory=list)
    orphans_stopped: list[str] = Field(default_factory=list)
    idle: list[str] = Field(default_factory=list)
    slept: list[str] = Field(default_factory=list)


# Node state report (agent → api_server, `POST /microvm/node/state`). The agent
# (microvm/internal/nodereport) applies the same caps before it sends.
NODE_REPORT_MAX_BODY_BYTES = 1 << 20
NODE_REPORT_MAX_VMS = 1024
NODE_REPORT_MAX_ENDED = 1024


class ReportedVm(BaseModel):
    """One VM of the agent's `List`, as the agent reports it."""

    model_config = ConfigDict(frozen=True)

    sandbox_id: str = Field(min_length=1, max_length=64)
    # Empty or not a tenant of this deployment: the pass skips the VM.
    tenant_id: str = Field(max_length=128, pattern=r"^[A-Za-z0-9_-]*$")
    attempt: int = Field(ge=0)
    generation: int = Field(ge=0)
    state: VmState
    template: str = Field(max_length=256)
    vcpus: int = Field(ge=0)
    mem_mib: int = Field(ge=0)
    scratch_gib: int = Field(ge=0)
    pid: int = Field(ge=0)
    started_at: datetime | None = None

    def to_agent_vm(self) -> AgentVm:
        return AgentVm(
            sandbox_id=self.sandbox_id,
            attempt=self.attempt,
            generation=self.generation,
            template=self.template,
            vcpus=self.vcpus,
            mem_mib=self.mem_mib,
            scratch_gib=self.scratch_gib,
            state=self.state,
            pid=self.pid,
            tenant_id=self.tenant_id,
            started_at=self.started_at,
        )


class EndedReason(str, Enum):
    # The VM process ended without a Stop (crash, guest power-off).
    EXITED = "EXITED"
    STOPPED = "STOPPED"


class ReportedEndedVm(BaseModel):
    """A VM instance that ended on the node within the agent's
    --ended-retention. The agent lists it in every report until then."""

    model_config = ConfigDict(frozen=True)

    sandbox_id: str = Field(min_length=1, max_length=64)
    tenant_id: str = Field(max_length=128, pattern=r"^[A-Za-z0-9_-]*$")
    attempt: int = Field(ge=0)
    generation: int = Field(ge=0)
    reason: EndedReason
    ended_at: datetime


class NodeStateReport(BaseModel):
    model_config = ConfigDict(frozen=True)

    node_id: str = Field(min_length=1, max_length=253)
    vms: list[ReportedVm] = Field(max_length=NODE_REPORT_MAX_VMS)
    ended: list[ReportedEndedVm] = Field(
        default_factory=list, max_length=NODE_REPORT_MAX_ENDED
    )


class NodeStateReportResult(BaseModel):
    # False when another replica is reconciling this node, or the pass ran
    # out of time; the next report runs it again.
    reconciled: bool
    report: ReconcileReport | None = None


class ExecCommand(BaseModel):
    model_config = ConfigDict(frozen=True)

    argv: list[str] = Field(min_length=1)
    # Absolute, or relative to the session directory. Default: the session
    # directory, or "/" with no session_id. Commands may use any VM path.
    cwd: str = ""
    # Added to the Init env (over the daemon's NO_COLOR, TERM=dumb, pager and
    # UTF-8 locale defaults).
    env: dict[str, str] = Field(default_factory=dict)
    # Open a stdin pipe for Interact. Otherwise stdin is /dev/null.
    stdin: bool = False
    # None = the daemon default (30 min); the daemon caps it.
    deadline_seconds: float | None = Field(default=None, gt=0)
    labels: dict[str, str] = Field(default_factory=dict)
    session_id: str = ""


class OutputStream(str, Enum):
    STDOUT = "STDOUT"
    STDERR = "STDERR"


class ExecCompletion(str, Enum):
    UNSPECIFIED = "UNSPECIFIED"
    EXITED = "EXITED"
    # A signal that the daemon did not send (for example the OOM killer).
    SIGNALED = "SIGNALED"
    CANCELED = "CANCELED"
    DEADLINE_EXCEEDED = "DEADLINE_EXCEEDED"


class ExecStarted(BaseModel):
    model_config = ConfigDict(frozen=True)

    execution_id: str
    pid: int
    started_at: datetime | None
    deadline_at: datetime | None


class ExecOutput(BaseModel):
    model_config = ConfigDict(frozen=True)

    stream: OutputStream
    offset: int
    data: bytes


class ExecGap(BaseModel):
    """The daemon dropped the bytes [start, end) of a stream."""

    model_config = ConfigDict(frozen=True)

    stream: OutputStream
    start: int
    end: int


class ExecResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    completion: ExecCompletion
    # Set for EXITED, -1 otherwise.
    exit_code: int
    signal: int
    finished_at: datetime | None
    stdout_bytes: int
    stderr_bytes: int


ExecEvent = ExecStarted | ExecOutput | ExecGap | ExecResult


class ExecState(str, Enum):
    UNSPECIFIED = "UNSPECIFIED"
    RUNNING = "RUNNING"
    ENDED = "ENDED"


class ExecutionRecord(BaseModel):
    model_config = ConfigDict(frozen=True)

    execution_id: str
    state: ExecState
    argv: list[str]
    labels: dict[str, str]
    pid: int
    started_at: datetime | None
    deadline_at: datetime | None
    stdout_bytes: int
    stderr_bytes: int
    result: ExecResult | None


class CancelSignal(str, Enum):
    SIGKILL = "SIGKILL"
    SIGINT = "SIGINT"
    SIGTERM = "SIGTERM"


class CancelResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    # None after a SIGINT or SIGTERM to a running execution: use stream or
    # inspect for its result.
    result: ExecResult | None
    already_ended: bool
    signaled: bool = False


# Guest daemon file calls. With a session_id, paths are relative to
# /home/onyx/workspaces/<session_id>/. With an empty session_id, read, write,
# list, delete and zip take an absolute path anywhere in the VM.


class FileType(str, Enum):
    UNSPECIFIED = "UNSPECIFIED"
    REGULAR = "REGULAR"
    DIRECTORY = "DIRECTORY"
    SYMLINK = "SYMLINK"
    OTHER = "OTHER"


class StatError(str, Enum):
    """Why a path's target has no facts."""

    MISSING = "MISSING"
    ESCAPES = "ESCAPES"
    LOOP = "LOOP"
    OTHER = "OTHER"


class PathStat(BaseModel):
    """StatFiles' facts of one session path: its own entry, and its target
    through the links inside the session directory."""

    model_config = ConfigDict(frozen=True)

    path: str
    exists: bool
    type: FileType
    mode: int
    # SYMLINK only: the stored target (invalid UTF-8 as U+FFFD).
    link_target: str
    target_error: StatError | None
    target_type: FileType
    target_mode: int
    device: int
    inode: int


class FileEntry(BaseModel):
    model_config = ConfigDict(frozen=True)

    path: str
    name: str
    type: FileType
    size: int
    mode: int
    modified_at: datetime | None
    # SYMLINK only.
    link_target: str


class WrittenFile(BaseModel):
    model_config = ConfigDict(frozen=True)

    info: FileEntry
    sha256: str


class FileListing(BaseModel):
    model_config = ConfigDict(frozen=True)

    entries: list[FileEntry]
    # A max_entries, max_depth or response size limit cut the listing.
    truncated: bool


class ZipSummary(BaseModel):
    model_config = ConfigDict(frozen=True)

    files: int
    input_bytes: int
    zip_bytes: int
    skipped: int


class DaemonCaptureSummary(BaseModel):
    """The end of a guest daemon CaptureSession stream."""

    model_config = ConfigDict(frozen=True)

    size_bytes: int
    sha256: str
    roots: list[str]


class ArchiveLimits(BaseModel):
    """Limits of one capture or restore. 0 = the daemon default."""

    model_config = ConfigDict(frozen=True)

    max_stored_bytes: int = Field(default=0, ge=0)
    max_expanded_bytes: int = Field(default=0, ge=0)
    max_entries: int = Field(default=0, ge=0)


class PresignedRequest(BaseModel):
    """A presigned object storage request. The agent sends exactly these
    headers. The URL is a credential: never log it."""

    model_config = ConfigDict(frozen=True)

    url: SecretStr
    method: str
    headers: dict[str, str] = Field(default_factory=dict)


class VmInstance(BaseModel):
    """One VM instance on a node, and its guest daemon key."""

    model_config = ConfigDict(frozen=True)

    sandbox_id: str
    attempt: int
    generation: int
    sandboxd_key: SecretStr


class SessionCapture(BaseModel):
    model_config = ConfigDict(frozen=True)

    capture_id: str
    size_bytes: int
    sha256: str
    files: int
    directories: int
    expanded_bytes: int
    excluded: int
    skipped: int
    changed: int
    roots: list[str]
    capture_ms: int
    # The agent deletes the spool after this time.
    expires_at: datetime | None


class CaptureUpload(BaseModel):
    model_config = ConfigDict(frozen=True)

    size_bytes: int
    sha256: str
    http_status: int
    etag: str
    upload_ms: int


class SessionRestore(BaseModel):
    model_config = ConfigDict(frozen=True)

    files: int
    directories: int
    expanded_bytes: int
    roots: list[str]
    restore_ms: int


class ManagedSlot(str, Enum):
    UNSPECIFIED = "UNSPECIFIED"
    A = "A"
    B = "B"


class ManagedImageInfo(BaseModel):
    model_config = ConfigDict(frozen=True)

    image_id: str
    image_sha256: str
    size_bytes: int
    fs_uuid: str
    files: int
    content_bytes: int
    built_at: datetime | None
    vms: int


class ManagedImagePut(BaseModel):
    model_config = ConfigDict(frozen=True)

    image: ManagedImageInfo
    built: bool
    build_ms: int
    removed: list[str]


class ManagedSwapResult(BaseModel):
    """SwapManaged result of one VM."""

    model_config = ConfigDict(frozen=True)

    sandbox_id: str
    ok: bool
    reason: HostAgentErrorReason | None
    message: str
    active: ManagedSlot
    changed: bool
    ms: int
    previous_in_use: bool


class HarnessBackend(str, Enum):
    """Where a harness sandbox runs."""

    FIRECRACKER = "firecracker"
    CONTAINER = "container"


class SandboxToolsOffReason(str, Enum):
    RUNTIME_WITHOUT_FIRECRACKER = "RUNTIME_WITHOUT_FIRECRACKER"
    TEMPLATE_NOT_CONFIGURED = "TEMPLATE_NOT_CONFIGURED"
    NO_REGISTERED_NODE = "NO_REGISTERED_NODE"
    # Nodes registered, but none is live with a compatible template.
    NO_LIVE_NODE_WITH_TEMPLATE = "NO_LIVE_NODE_WITH_TEMPLATE"
    NODE_STATE_UNREADABLE = "NODE_STATE_UNREADABLE"


class SandboxNodeStatus(BaseModel):
    node_id: str
    live: bool
    draining: bool
    has_template: bool
    last_report_age_seconds: int | None
    # From the node's last report pass that read its info; None before one.
    agent_version: str | None
    templates: list[str]
    vm_count: int | None
    # 0 is no cap.
    max_vms: int | None
    vm_slots_used: int | None = None


class SandboxStatus(BaseModel):
    runtime: SandboxRuntime
    template: str
    tools_offered: bool
    tools_off_reason: SandboxToolsOffReason | None
    container_backend: bool
    # Where a sandbox that starts now runs; None when tools are off. A
    # running sandbox stays on its backend until it stops.
    new_sandbox_backend: HarnessBackend | None
    # Why Firecracker serves no new sandbox; None when it does.
    firecracker_off_reason: SandboxToolsOffReason | None
    nodes: list[SandboxNodeStatus]


class NodeDemand(BaseModel):
    """The KVM node count that VM demand needs (`microvm.node_demand`)."""

    model_config = ConfigDict(frozen=True)

    desired_nodes: int
    live_nodes: int
    nodes_with_vms: int
    # Pause pods on nodes that take no new VM; each adds a replica.
    held_pause_pods: int
    vm_slots_used: int
    vm_slots_free: int
