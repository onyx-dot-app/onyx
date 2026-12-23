import type { IconFunctionComponent } from "@opal/types";
import type { StatusColor } from "@opal/types";
import { IconLoader } from "@opal/loaders";
import {
  SvgAlertTriangle,
  SvgCheckCircle,
  SvgClock,
  SvgPause,
  SvgTrash,
  SvgXCircle,
  SvgXOctagon,
} from "@opal/icons";
import {
  type CCPairRun,
  type CCPairRunKind,
  type CheckRunStatus,
  ConnectorCredentialPairStatus,
  type ConnectorSyncState,
  type IndexingConnectorStatus,
  type IndexingHold,
  type IndexingHoldReason,
  type PruneRunStatus,
} from "@/lib/connectors/types";
import type { ValidStatuses } from "@/lib/types";

/** One pair or attempt state as its status tag shows it. */
export interface StatusTag {
  icon: IconFunctionComponent;
  color: StatusColor;
  /** Key under `admin.status.badges`. */
  labelKey:
    | "deleting"
    | "paused"
    | "scheduled"
    | "waiting"
    | "initialIndexing"
    | "refreshing"
    | "invalid"
    | "indexing"
    | "canceled"
    | "interrupted"
    | "indexed"
    | "backfilling"
    | "backfilled"
    | "failed"
    | "syncing"
    | "synced"
    | "pruning"
    | "pruned"
    | "checking"
    | "passed"
    | "failedToRun";
}

const TAGS = {
  deleting: { icon: SvgTrash, color: "queued", labelKey: "deleting" },
  paused: { icon: SvgPause, color: "pending", labelKey: "paused" },
  scheduled: { icon: SvgClock, color: "queued", labelKey: "scheduled" },
  waiting: { icon: SvgClock, color: "default", labelKey: "waiting" },
  initialIndexing: {
    icon: IconLoader,
    color: "info",
    labelKey: "initialIndexing",
  },
  refreshing: { icon: IconLoader, color: "info", labelKey: "refreshing" },
  invalid: { icon: SvgXOctagon, color: "error", labelKey: "invalid" },
  indexing: { icon: IconLoader, color: "info", labelKey: "indexing" },
  canceled: { icon: SvgXCircle, color: "default", labelKey: "canceled" },
  // Resumes on its own, so it reads neutral rather than as indexed.
  interrupted: { icon: SvgXCircle, color: "default", labelKey: "interrupted" },
  indexed: { icon: SvgCheckCircle, color: "success", labelKey: "indexed" },
  backfilling: { icon: IconLoader, color: "info", labelKey: "backfilling" },
  backfilled: {
    icon: SvgCheckCircle,
    color: "success",
    labelKey: "backfilled",
  },
  failed: { icon: SvgXOctagon, color: "error", labelKey: "failed" },
  syncing: { icon: IconLoader, color: "info", labelKey: "syncing" },
  synced: { icon: SvgCheckCircle, color: "success", labelKey: "synced" },
  pruning: { icon: IconLoader, color: "info", labelKey: "pruning" },
  pruned: { icon: SvgCheckCircle, color: "success", labelKey: "pruned" },
  checking: { icon: IconLoader, color: "info", labelKey: "checking" },
  passed: { icon: SvgCheckCircle, color: "success", labelKey: "passed" },
  failedToRun: { icon: SvgXOctagon, color: "error", labelKey: "failedToRun" },
} satisfies Record<StatusTag["labelKey"], StatusTag>;

const INITIAL_INDEXING_QUEUED_TAG: StatusTag = {
  icon: SvgClock,
  color: "queued",
  labelKey: "initialIndexing",
};

const INITIAL_INDEXING_STOPPED_TAG: StatusTag = {
  icon: SvgClock,
  color: "default",
  labelKey: "initialIndexing",
};

/** The warning look of an open error or warning count, on rows, run lines and the activity panel. */
export const ERROR_COUNT_TAG = {
  icon: SvgAlertTriangle,
  color: "warning",
} as const satisfies Pick<StatusTag, "icon" | "color">;

function isFailedCheckHold(hold: IndexingHold | null | undefined): boolean {
  return hold != null && hold.reason !== "checks_running";
}

function initialIndexingIdleTag(
  lastAttemptStatus: ValidStatuses | null | undefined
): StatusTag {
  if (lastAttemptStatus === "canceled" || lastAttemptStatus === "interrupted") {
    return INITIAL_INDEXING_STOPPED_TAG;
  }
  return INITIAL_INDEXING_QUEUED_TAG;
}

/** The tag for the pair's indexing status on the Detail page.
 * Priority: Deleting > Paused > Hard-stop Failed (Invalid / failed check hold)
 * > Live (Initial Indexing / Refreshing) > Runtime Failed (repeated or failed initial index)
 * > Indexed (ACTIVE) > Initial Indexing (queued/stopped) > Scheduled. */
export function ccPairStatusTag(
  status: ConnectorCredentialPairStatus,
  inRepeatedErrorState: boolean,
  lastAttemptStatus: ValidStatuses | null | undefined,
  indexingHold?: IndexingHold | null
): StatusTag {
  if (status === ConnectorCredentialPairStatus.DELETING) return TAGS.deleting;
  if (status === ConnectorCredentialPairStatus.PAUSED) return TAGS.paused;
  if (status === ConnectorCredentialPairStatus.INVALID) return TAGS.failed;
  if (isFailedCheckHold(indexingHold)) return TAGS.failed;
  if (lastAttemptStatus === "in_progress") {
    return status === ConnectorCredentialPairStatus.ACTIVE
      ? TAGS.refreshing
      : TAGS.initialIndexing;
  }
  if (inRepeatedErrorState) return TAGS.failed;
  if (
    (status === ConnectorCredentialPairStatus.SCHEDULED ||
      status === ConnectorCredentialPairStatus.INITIAL_INDEXING) &&
    lastAttemptStatus === "failed"
  ) {
    return TAGS.failed;
  }
  if (status === ConnectorCredentialPairStatus.ACTIVE) return TAGS.indexed;
  if (status === ConnectorCredentialPairStatus.INITIAL_INDEXING) {
    return initialIndexingIdleTag(lastAttemptStatus);
  }
  return TAGS.scheduled;
}

function pruneStatusTag(status: PruneRunStatus): StatusTag {
  switch (status) {
    case "in_progress":
      return TAGS.pruning;
    case "success":
      return TAGS.pruned;
    case "failed":
      return TAGS.failed;
    case "canceled":
      return TAGS.canceled;
  }
}

function checkRunStatusTag(status: CheckRunStatus): StatusTag {
  switch (status) {
    case "running":
      return TAGS.checking;
    case "passed":
      return TAGS.passed;
    case "failed":
      return TAGS.failed;
    case "failed_to_run":
      return TAGS.failedToRun;
  }
}

/** The tag of one run in the pair's run list, whatever its kind. */
export function runStatusTag(run: CCPairRun): StatusTag {
  switch (run.kind) {
    case "indexing":
      return attemptStatusTag(
        run.attempt.status,
        run.attempt.is_backfill ? "backfill" : "indexing"
      );
    case "doc_permission_sync":
    case "group_sync":
      return attemptStatusTag(run.attempt.status, "sync");
    case "pruning":
      return pruneStatusTag(run.attempt.status);
    case "checks":
      return checkRunStatusTag(run.attempt.status);
  }
}

/** A status page bucket's tag, as its row and its header count show it. */
export function bucketStatusTag(status: IndexingConnectorStatus): StatusTag {
  return TAGS[status];
}

/** The tag for a row of the Overview page, matching the unified 8-step priority. */
export function connectorRowStatusTag(
  ccPairStatus: ConnectorCredentialPairStatus,
  status: IndexingConnectorStatus,
  lastAttemptStatus: ValidStatuses | null | undefined,
  indexingHoldReason?: IndexingHoldReason | null
): StatusTag {
  if (ccPairStatus === ConnectorCredentialPairStatus.DELETING) {
    return TAGS.deleting;
  }
  if (ccPairStatus === ConnectorCredentialPairStatus.PAUSED) {
    return TAGS.paused;
  }
  if (ccPairStatus === ConnectorCredentialPairStatus.INVALID) {
    return TAGS.failed;
  }
  if (indexingHoldReason != null && indexingHoldReason !== "checks_running") {
    return TAGS.failed;
  }
  if (status === "indexing") {
    return ccPairStatus === ConnectorCredentialPairStatus.ACTIVE
      ? TAGS.refreshing
      : TAGS.initialIndexing;
  }
  if (status === "failed") {
    return TAGS.failed;
  }
  if (status === "indexed") {
    return TAGS.indexed;
  }
  if (
    status === "scheduled" &&
    ccPairStatus === ConnectorCredentialPairStatus.INITIAL_INDEXING
  ) {
    return initialIndexingIdleTag(lastAttemptStatus);
  }
  return bucketStatusTag(status);
}

export interface PermissionsSyncStatusInput {
  ccPairStatus: ConnectorCredentialPairStatus;
  docSyncRun: Extract<CCPairRun, { kind: "doc_permission_sync" }> | undefined;
  groupSyncRun: Extract<CCPairRun, { kind: "group_sync" }> | undefined;
  permissionSyncState?: ConnectorSyncState | null;
  groupSyncState?: ConnectorSyncState | null;
  lastSynced: string | null;
  loadFailed: boolean;
  lastAttemptStatus: ValidStatuses | null;
}

function isSyncFailed(state: ConnectorSyncState | null | undefined): boolean {
  return state === "failed_transient" || state === "failed_escalated";
}

/** Combined Permissions Sync card tag across document permission sync and group membership sync.
 * Priority: Deleting > Syncing (even while winding down on Pause) > Paused > Invalid (Failed)
 * > Failed (doc or group sync) > Synced > Scheduled (genuinely queued) > Waiting (prerequisite-blocked). */
export function permissionsSyncStatusTag({
  ccPairStatus,
  docSyncRun,
  groupSyncRun,
  permissionSyncState,
  groupSyncState,
  lastSynced,
  loadFailed,
  lastAttemptStatus,
}: PermissionsSyncStatusInput): StatusTag {
  if (ccPairStatus === ConnectorCredentialPairStatus.DELETING) {
    return TAGS.deleting;
  }
  const docRunning =
    docSyncRun?.attempt.status === "in_progress" ||
    permissionSyncState === "syncing";
  const groupRunning =
    groupSyncRun?.attempt.status === "in_progress" ||
    groupSyncState === "syncing";
  if (docRunning || groupRunning) {
    return TAGS.syncing;
  }
  if (ccPairStatus === ConnectorCredentialPairStatus.PAUSED) {
    return TAGS.paused;
  }
  if (ccPairStatus === ConnectorCredentialPairStatus.INVALID) {
    return TAGS.failed;
  }
  const docFailed =
    permissionSyncState !== undefined
      ? isSyncFailed(permissionSyncState)
      : docSyncRun?.attempt.status === "failed";
  const groupFailed =
    groupSyncState !== undefined
      ? isSyncFailed(groupSyncState)
      : groupSyncRun?.attempt.status === "failed";
  if (
    docFailed ||
    groupFailed ||
    (loadFailed && lastAttemptStatus === "failed")
  ) {
    return TAGS.failed;
  }
  const hasSucceeded =
    lastSynced !== null ||
    docSyncRun?.attempt.status === "success" ||
    docSyncRun?.attempt.status === "completed_with_errors";
  if (hasSucceeded) {
    return TAGS.synced;
  }
  if (
    docSyncRun?.attempt.status === "not_started" ||
    groupSyncRun?.attempt.status === "not_started"
  ) {
    return TAGS.scheduled;
  }
  if (
    ccPairStatus === ConnectorCredentialPairStatus.SCHEDULED ||
    ccPairStatus === ConnectorCredentialPairStatus.INITIAL_INDEXING
  ) {
    return TAGS.waiting;
  }
  return TAGS.scheduled;
}

/** What an attempt does, which names its live and finished tags. */
export type AttemptWork = "indexing" | "backfill" | "sync";

const LIVE_TAGS = {
  indexing: TAGS.indexing,
  backfill: TAGS.backfilling,
  sync: TAGS.syncing,
} satisfies Record<AttemptWork, StatusTag>;

const DONE_TAGS = {
  indexing: TAGS.indexed,
  backfill: TAGS.backfilled,
  sync: TAGS.synced,
} satisfies Record<AttemptWork, StatusTag>;

/** One attempt's tag. A sync reads "Syncing" and "Synced" and a backfill "Backfilling" and "Backfilled" where indexing reads "Indexing" and "Indexed". */
export function attemptStatusTag(
  status: ValidStatuses | null,
  work: AttemptWork
): StatusTag {
  switch (status) {
    case null:
    case "not_started":
      return TAGS.scheduled;
    case "in_progress":
      return LIVE_TAGS[work];
    case "success":
    // Shares the success tag: the warning count beside it carries the document errors.
    case "completed_with_errors":
      return DONE_TAGS[work];
    case "failed":
      return TAGS.failed;
    case "interrupted":
      return TAGS.interrupted;
    case "canceled":
      return TAGS.canceled;
    case "invalid":
      return TAGS.invalid;
  }
}

/** An index run that retries a pair's failed documents. */
export function isRetryRun(run: CCPairRun): boolean {
  return run.kind === "indexing" && run.is_retry === true;
}

/** Key under `admin.connector.runs.kinds`. Backfills and retries read apart from the pair's regular indexing. */
export function runKindLabelKey(
  run: CCPairRun
): CCPairRunKind | "backfill" | "retry" {
  if (run.kind !== "indexing") return run.kind;
  if (isRetryRun(run)) return "retry";
  return run.attempt.is_backfill ? "backfill" : run.kind;
}
