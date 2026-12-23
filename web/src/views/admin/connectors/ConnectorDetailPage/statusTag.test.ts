/** Precedence of the connector header's status tag, the status page's buckets as rows and counts show them, permissions sync status, and how a run's kind and tag read. */
import {
  type CCPairRun,
  ConnectorCredentialPairStatus,
  INDEXING_CONNECTOR_STATUSES,
  PermissionSyncStatusEnum,
} from "@/lib/connectors/types";
import type { IndexAttemptSnapshot, ValidStatuses } from "@/lib/types";
import {
  bucketStatusTag,
  ccPairStatusTag,
  connectorRowStatusTag,
  type PermissionsSyncStatusInput,
  permissionsSyncStatusTag,
  runKindLabelKey,
  runStatusTag,
} from "@/views/admin/connectors/ConnectorDetailPage/statusTag";

const ACTIVE = ConnectorCredentialPairStatus.ACTIVE;

describe("ccPairStatusTag", () => {
  it("keeps ACTIVE indexed on a single transient failure", () => {
    expect(ccPairStatusTag(ACTIVE, false, "failed").labelKey).toBe("indexed");
  });

  it("reads failed when the first run failed", () => {
    expect(
      ccPairStatusTag(
        ConnectorCredentialPairStatus.INITIAL_INDEXING,
        false,
        "failed"
      ).labelKey
    ).toBe("failed");
  });

  it("keeps deleting (purple), paused (amber) and invalid (folded to failed) ahead of a failed run", () => {
    const deleting = ccPairStatusTag(
      ConnectorCredentialPairStatus.DELETING,
      false,
      "failed"
    );
    expect(deleting.labelKey).toBe("deleting");
    expect(deleting.color).toBe("queued");

    expect(
      ccPairStatusTag(ConnectorCredentialPairStatus.PAUSED, false, "failed")
        .labelKey
    ).toBe("paused");

    expect(
      ccPairStatusTag(ConnectorCredentialPairStatus.INVALID, false, "failed")
        .labelKey
    ).toBe("failed");
  });

  it("reads failed for a failed pre-index check hold", () => {
    expect(
      ccPairStatusTag(
        ConnectorCredentialPairStatus.SCHEDULED,
        false,
        "not_started",
        {
          reason: "required_checks_failed",
          failed_checks: [],
          index_attempt_id: null,
        }
      ).labelKey
    ).toBe("failed");
  });

  it("reads failed for repeated failures with no live run", () => {
    expect(ccPairStatusTag(ACTIVE, true, "success").labelKey).toBe("failed");
  });

  it("reads indexed when the latest run succeeded", () => {
    expect(ccPairStatusTag(ACTIVE, false, "success").labelKey).toBe("indexed");
  });

  it("reads refreshing when an ACTIVE run is live despite repeated failures", () => {
    expect(ccPairStatusTag(ACTIVE, true, "in_progress").labelKey).toBe(
      "refreshing"
    );
  });

  it("reads initialIndexing when an INITIAL_INDEXING run is live", () => {
    expect(
      ccPairStatusTag(
        ConnectorCredentialPairStatus.INITIAL_INDEXING,
        false,
        "in_progress"
      ).labelKey
    ).toBe("initialIndexing");
  });

  it("keeps ACTIVE indexed while the next periodic refresh waits in the queue", () => {
    expect(ccPairStatusTag(ACTIVE, false, "not_started").labelKey).toBe(
      "indexed"
    );
  });

  it("reads scheduled for a brand-new SCHEDULED connector", () => {
    expect(
      ccPairStatusTag(
        ConnectorCredentialPairStatus.SCHEDULED,
        false,
        "not_started"
      ).labelKey
    ).toBe("scheduled");
  });
});

describe("status page buckets", () => {
  it("gives every bucket the tag of the same name", () => {
    for (const status of INDEXING_CONNECTOR_STATUSES) {
      expect(bucketStatusTag(status).labelKey).toBe(status);
    }
  });

  it("reads deleting (purple) for a row in the deleting bucket", () => {
    const tag = connectorRowStatusTag(
      ConnectorCredentialPairStatus.DELETING,
      "deleting",
      "failed"
    );
    expect(tag.labelKey).toBe("deleting");
    expect(tag.color).toBe("queued");
  });

  it("folds invalid into failed for an invalid pair in the failed bucket", () => {
    expect(
      connectorRowStatusTag(
        ConnectorCredentialPairStatus.INVALID,
        "failed",
        "success"
      ).labelKey
    ).toBe("failed");
  });

  it("reads refreshing for an ACTIVE pair in the indexing bucket and initialIndexing for INITIAL_INDEXING", () => {
    expect(
      connectorRowStatusTag(ACTIVE, "indexing", "in_progress").labelKey
    ).toBe("refreshing");
    expect(
      connectorRowStatusTag(
        ConnectorCredentialPairStatus.INITIAL_INDEXING,
        "indexing",
        "in_progress"
      ).labelKey
    ).toBe("initialIndexing");
  });
});

describe("permissionsSyncStatusTag", () => {
  const baseInput = {
    ccPairStatus: ACTIVE,
    docSyncRun: undefined,
    groupSyncRun: undefined,
    permissionSyncState: null,
    groupSyncState: null,
    lastSynced: null,
    loadFailed: false,
    lastAttemptStatus: null,
  };

  it("reads purple deleting during deletion", () => {
    const tag = permissionsSyncStatusTag({
      ...baseInput,
      ccPairStatus: ConnectorCredentialPairStatus.DELETING,
      lastSynced: "2026-01-01T00:00:00Z",
    });
    expect(tag.labelKey).toBe("deleting");
    expect(tag.color).toBe("queued");
  });

  it("reads gray waiting while waiting on first index", () => {
    const tag = permissionsSyncStatusTag({
      ...baseInput,
      ccPairStatus: ConnectorCredentialPairStatus.INITIAL_INDEXING,
    });
    expect(tag.labelKey).toBe("waiting");
    expect(tag.color).toBe("default");
  });

  it("reads syncing when either doc or group sync is running, even if paused", () => {
    const tag = permissionsSyncStatusTag({
      ...baseInput,
      ccPairStatus: ConnectorCredentialPairStatus.PAUSED,
      groupSyncState: "syncing",
    });
    expect(tag.labelKey).toBe("syncing");
    expect(tag.color).toBe("info");
  });

  it("reads failed when group sync fails even if doc sync succeeded", () => {
    const tag = permissionsSyncStatusTag({
      ...baseInput,
      lastSynced: "2026-01-01T00:00:00Z",
      groupSyncState: "failed_escalated",
    });
    expect(tag.labelKey).toBe("failed");
    expect(tag.color).toBe("error");
  });

  it("ignores a stale failed group sync run when groupSyncState is null after reset", () => {
    const tag = permissionsSyncStatusTag({
      ...baseInput,
      ccPairStatus: ConnectorCredentialPairStatus.ACTIVE,
      lastSynced: null,
      groupSyncState: null,
      groupSyncRun: {
        kind: "group_sync",
        attempt: { status: "failed" },
      } as unknown as PermissionsSyncStatusInput["groupSyncRun"],
    });
    expect(tag.labelKey).toBe("scheduled");
  });

  it("keeps synced when a periodic sync is canceled after a prior sync", () => {
    const canceledRun: Extract<CCPairRun, { kind: "doc_permission_sync" }> = {
      kind: "doc_permission_sync",
      time_created: "2026-01-01T00:00:00Z",
      resolved_at: null,
      superseded: false,
      attempt: {
        id: 1,
        status: PermissionSyncStatusEnum.CANCELED,
        total_docs_synced: 0,
        docs_with_permission_errors: 0,
        error_message: null,
        full_exception_trace: null,
        time_created: "2026-01-01T00:00:00Z",
        time_started: "2026-01-01T00:00:00Z",
        time_finished: "2026-01-01T00:01:00Z",
      },
    };
    const tag = permissionsSyncStatusTag({
      ...baseInput,
      docSyncRun: canceledRun,
      lastSynced: "2025-12-31T00:00:00Z",
    });
    expect(tag.labelKey).toBe("synced");
  });
});

function indexingRun(status: ValidStatuses, isBackfill: boolean): CCPairRun {
  const attempt: IndexAttemptSnapshot = {
    id: 1,
    status,
    from_beginning: false,
    new_docs_indexed: 0,
    docs_removed_from_index: 0,
    total_docs_indexed: 0,
    error_msg: null,
    error_count: 0,
    open_doc_error_count: 0,
    open_error_count: 0,
    full_exception_trace: null,
    time_started: null,
    time_updated: "2026-01-01T00:00:00Z",
    time_finished: null,
    is_new_model: false,
    is_backfill: isBackfill,
  };
  return {
    kind: "indexing",
    time_created: "2026-01-01T00:00:00Z",
    attempt,
    resolved_at: null,
    superseded: false,
  };
}

describe("backfill runs", () => {
  it("names a backfill attempt apart from regular indexing", () => {
    expect(runKindLabelKey(indexingRun("success", true))).toBe("backfill");
    expect(runKindLabelKey(indexingRun("success", false))).toBe("indexing");
  });

  it("reads backfilling while a backfill runs and backfilled once it succeeds", () => {
    expect(runStatusTag(indexingRun("in_progress", true)).labelKey).toBe(
      "backfilling"
    );
    expect(runStatusTag(indexingRun("success", true)).labelKey).toBe(
      "backfilled"
    );
    expect(runStatusTag(indexingRun("in_progress", false)).labelKey).toBe(
      "indexing"
    );
  });

  it("keeps the shared failed tag for a failed backfill", () => {
    expect(runStatusTag(indexingRun("failed", true)).labelKey).toBe("failed");
  });
});
