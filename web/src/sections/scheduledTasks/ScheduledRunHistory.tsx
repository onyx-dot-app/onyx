"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";
import useSWR, { mutate } from "swr";
import useSWRInfinite from "swr/infinite";
import { useTranslations } from "next-intl";
import {
  Button,
  IconTooltip,
  Table,
  Text,
  Tooltip,
  type TableColumn,
} from "@opal/components";
import { Section, toast } from "@opal/layouts";
import { SvgAlertTriangle } from "@opal/icons";
import { SvgLongWait } from "@opal/illustrations";
import { useScreenSize } from "@opal/hooks";
import UnseenMarker from "@/refresh-components/UnseenMarker";
import { formatRunDuration, isRunUnviewed } from "@/lib/scheduledTasks/utils";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { useAppPosition } from "@/lib/navigation/hooks";
import {
  revalidateScheduledRunViews,
  useScheduledTaskFormat,
} from "@/lib/scheduledTasks/hooks";
import {
  listScheduledTaskRuns,
  markScheduledRunsViewed,
} from "@/lib/scheduledTasks/svc";
import type {
  ScheduledRunListResponse,
  ScheduledRunSummary,
} from "@/lib/scheduledTasks/types";
import { SWR_KEYS } from "@/lib/swr-keys";
import { CustomizeEmpty } from "@/sections/customize/CustomizeList";
import { RunStatusBadge } from "@/sections/scheduledTasks/StatusBadges";
import { answerPlainText } from "@/lib/chatFind/match";

const RUNS_PAGE_SIZE = 50;
const RUNS_MAX_PAGE_SIZE = 100;
const REFRESH_INTERVAL_MS = 5000;

type ClosedReason = "queued" | "skipped" | "deleted" | "noChat" | "retired";

/** A row of the run history: one run, or consecutive skipped runs with the
 * same reason. The row keeps the newest run of the group. */
interface RunRow extends ScheduledRunSummary {
  skippedCount: number;
}

/** Folds each series of consecutive skips with the same reason into one row,
 * so a slow task that skips each fire does not fill the history. `runs` is
 * newest first. */
function groupSkippedRuns(runs: ScheduledRunSummary[]): RunRow[] {
  const rows: RunRow[] = [];
  for (const run of runs) {
    const previous = rows[rows.length - 1];
    if (
      previous &&
      run.status === "SKIPPED" &&
      previous.status === "SKIPPED" &&
      previous.skip_reason === run.skip_reason
    ) {
      previous.skippedCount += 1;
      continue;
    }
    rows.push({ ...run, skippedCount: 1 });
  }
  return rows;
}

/** Why a run has no chat to open, or null when it has one. */
function closedReason(run: ScheduledRunSummary): ClosedReason | null {
  if (run.chat_session_id) return null;
  if (run.status === "QUEUED" || run.status === "RUNNING") return "queued";
  if (run.status === "SKIPPED") return "skipped";
  if (run.error_class === "chat_deleted") return "deleted";
  // A chat run can end before its chat starts, but it never succeeds without
  // one: a succeeded run with no chat ran before scheduled tasks moved to chat.
  return run.status === "SUCCEEDED" ? "retired" : "noChat";
}

interface ClosedCellProps {
  run: ScheduledRunSummary;
  children: ReactNode;
  /** Replaces why the run does not open, such as a detail the cell cuts off. */
  tooltip?: string;
}

function ClosedCell({ run, children, tooltip }: ClosedCellProps) {
  const t = useTranslations("scheduledTasks.runs.closed");
  const reason = closedReason(run);
  const cellRef = useRef<HTMLDivElement>(null);
  const [hovered, setHovered] = useState(false);
  const [tapped, setTapped] = useState(false);

  useEffect(() => {
    if (!tapped) return;
    function closeOnOutsidePress(event: PointerEvent) {
      if (!cellRef.current?.contains(event.target as Node)) setTapped(false);
    }
    document.addEventListener("pointerdown", closeOnOutsidePress);
    return () =>
      document.removeEventListener("pointerdown", closeOnOutsidePress);
  }, [tapped]);

  if (!reason) return <>{children}</>;
  return (
    // Not dimmed: a run without a chat (queued, skipped or older) is still a
    // run to read. The tooltip says why it does not open. The cell tracks its
    // own hover, so the whole cell shows it, and a tap shows it on touch.
    <Tooltip
      tooltip={
        tooltip ||
        // A sign-in skip names what to fix, which the cell can cut off.
        (run.skip_reason === "needs_sign_in" && run.error_detail
          ? run.error_detail
          : t(reason))
      }
      side="top"
      open={hovered || tapped}
    >
      <div
        ref={cellRef}
        data-run-closed
        className="w-full cursor-default"
        onPointerEnter={(event) => {
          if (event.pointerType === "mouse") setHovered(true);
        }}
        onPointerLeave={(event) => {
          if (event.pointerType === "mouse") setHovered(false);
        }}
        onPointerDown={(event) => {
          if (event.pointerType !== "mouse") setTapped((open) => !open);
        }}
      >
        {children}
      </div>
    </Tooltip>
  );
}

interface ScheduledRunHistoryProps {
  taskId: string;
}

export default function ScheduledRunHistory({
  taskId,
}: ScheduledRunHistoryProps) {
  const t = useTranslations("scheduledTasks.runs");
  const { isMobile } = useScreenSize();
  const tTasks = useTranslations("scheduledTasks");
  const appPosition = useAppPosition();
  const timeFormat = useScheduledTaskFormat();
  const [markingViewed, setMarkingViewed] = useState(false);
  const unviewedSignature = useRef<string | null>(null);

  // Every refresh refetches each loaded page in cursor order, so a run
  // pushed off the first page stays listed and keeps updating.
  const {
    data: pages,
    error,
    isLoading,
    isValidating,
    size,
    setSize,
    mutate: refreshRuns,
  } = useSWRInfinite<ScheduledRunListResponse>(
    (index, previous: ScheduledRunListResponse | null) =>
      index === 0
        ? SWR_KEYS.chatScheduledTaskRunsPage(taskId, RUNS_PAGE_SIZE)
        : previous?.next_cursor
          ? SWR_KEYS.chatScheduledTaskRunsPage(
              taskId,
              RUNS_PAGE_SIZE,
              previous.next_cursor
            )
          : null,
    errorHandlingFetcher,
    {
      refreshInterval: REFRESH_INTERVAL_MS,
      revalidateAll: true,
      // The sidebar polls slowly, so tell it when a run turns unviewed.
      onSuccess: (loaded) => {
        const unviewed = loaded
          .flatMap((page) => page.items)
          .filter(isRunUnviewed)
          .map((run) => `${run.id}:${run.revision}`)
          .join();
        if (unviewedSignature.current === unviewed) return;
        unviewedSignature.current = unviewed;
        void mutate(SWR_KEYS.chatScheduledTasksUnviewedCount);
      },
    }
  );
  const { data: unviewedProbe } = useSWR<ScheduledRunListResponse>(
    SWR_KEYS.chatScheduledTaskHasUnviewedRuns(taskId),
    errorHandlingFetcher,
    { refreshInterval: REFRESH_INTERVAL_MS }
  );

  const runs: ScheduledRunSummary[] = [];
  const seen = new Set<string>();
  for (const run of (pages ?? []).flatMap((page) => page.items)) {
    if (seen.has(run.id)) continue;
    seen.add(run.id);
    runs.push(run);
  }
  const rows = groupSkippedRuns(runs);
  const loadMoreCursor = pages?.[pages.length - 1]?.next_cursor ?? null;
  const loadingMore = isValidating && size > (pages?.length ?? 0);
  const hasUnviewed =
    runs.some(isRunUnviewed) ||
    (unviewedProbe?.items.some(isRunUnviewed) ?? false);

  async function loadMore() {
    try {
      await setSize(size + 1);
    } catch {
      toast.error(t("loadFailed"));
    }
  }

  async function markAllViewed() {
    setMarkingViewed(true);
    let marked = false;
    try {
      // A marked run leaves the unviewed filter, so each pass reads the next batch.
      for (;;) {
        const page = await listScheduledTaskRuns(taskId, {
          limit: RUNS_MAX_PAGE_SIZE,
          unviewed: true,
        });
        if (page.items.length === 0) break;
        await markScheduledRunsViewed(taskId, page.items);
        marked = true;
        if (page.items.length < RUNS_MAX_PAGE_SIZE) break;
      }
    } catch {
      toast.error(t("markAllViewedFailed"));
    } finally {
      if (marked) {
        await revalidateScheduledRunViews(taskId).catch(() => undefined);
      }
      // Also when nothing was left to mark: another tab may have viewed a
      // loaded row.
      await refreshRuns().catch(() => undefined);
      setMarkingViewed(false);
    }
  }

  function runDetail(run: ScheduledRunSummary): string {
    // The summary is the answer's markdown; one line of it reads as text.
    // One of only images or citations has none, so the rest still apply.
    const summary = run.summary ? answerPlainText(run.summary) : "";
    if (summary) return summary;
    if (closedReason(run) === "retired") return t("retiredDetail");
    // Each sentence ends with the next step, which depends on a chat to open.
    const hasChat = run.chat_session_id ? "true" : "false";
    if (run.error_class === "needs_integration" && run.error_detail)
      return t("needsIntegration", { names: run.error_detail });
    if (run.error_class === "agent_exception" && run.error_detail)
      return t("errorDetail", {
        detail: run.error_detail.replace(/[.!\s]+$/, ""),
        hasChat,
      });
    if (run.error_class)
      return t("errorClass", { errorClass: run.error_class, hasChat });
    if (run.skip_reason === "needs_sign_in" && run.error_detail)
      return run.error_detail;
    if (run.skip_reason) return t("skipReason", { reason: run.skip_reason });
    return "";
  }

  // Phone screens drop these, so the table fits the screen width.
  const secondaryColumns: TableColumn<RunRow>[] = [
    {
      kind: "display",
      id: "duration",
      title: t("columns.duration"),
      width: { weight: 12 },
      cell: (row) => (
        <ClosedCell run={row}>
          <Text as="p" font="main-ui-body" color="text-03" maxLines={1}>
            {formatRunDuration(row.started_at, row.finished_at)}
          </Text>
        </ClosedCell>
      ),
    },
    {
      kind: "display",
      id: "trigger",
      title: t("columns.trigger"),
      width: { weight: 14 },
      cell: (row) => (
        <ClosedCell run={row}>
          <Text as="p" font="main-ui-body" color="text-03" maxLines={1}>
            {t("trigger", { source: row.trigger_source })}
          </Text>
        </ClosedCell>
      ),
    },
  ];

  const columns: TableColumn<RunRow>[] = [
    {
      kind: "data",
      field: "started_at",
      title: t("columns.started"),
      weight: 20,
      cell: (startedAt, row) => (
        <ClosedCell run={row}>
          <Section
            flexDirection="row"
            justifyContent="start"
            height="auto"
            gap={1.5}
          >
            {isRunUnviewed(row) && (
              <UnseenMarker
                label={tTasks("unviewedResults")}
                className="shrink-0"
              />
            )}
            <Tooltip
              tooltip={timeFormat.relative(startedAt)}
              side="top"
              suppressed={closedReason(row) !== null}
            >
              <Text as="p" font="main-ui-body" color="text-04" maxLines={1}>
                {timeFormat.absolute(startedAt)}
              </Text>
            </Tooltip>
          </Section>
        </ClosedCell>
      ),
    },
    {
      kind: "data",
      field: "status",
      title: t("columns.status"),
      weight: 18,
      cell: (status, row) => (
        <ClosedCell run={row}>
          <Section
            flexDirection="row"
            justifyContent="start"
            height="auto"
            gap={1}
            data-run-status={status}
          >
            <RunStatusBadge status={status} errorClass={row.error_class} />
            {row.skippedCount > 1 && (
              <Text
                as="p"
                font="secondary-body"
                color="text-03"
                maxLines={1}
                data-skipped-count={row.skippedCount}
              >
                {t("skippedCount", { count: row.skippedCount })}
              </Text>
            )}
          </Section>
        </ClosedCell>
      ),
    },
    ...(isMobile ? [] : secondaryColumns),
    {
      kind: "data",
      id: "detail",
      value: runDetail,
      title: t("columns.detail"),
      weight: 36,
      sortable: false,
      // Long failure text must not widen the table on a phone.
      truncate: true,
      cell: (_detail, row) => (
        // The next step is at the end of the detail, where the cell cuts it.
        <ClosedCell run={row} tooltip={runDetail(row)}>
          <Section
            flexDirection="row"
            justifyContent="start"
            height="auto"
            gap={1}
          >
            {/* The keyboard reaches a skip reason that the cell cuts off; the
                cell's own tooltip says why the run does not open. */}
            {row.status === "SKIPPED" && runDetail(row) && (
              <IconTooltip
                icon={SvgAlertTriangle}
                status="warning"
                tooltip={runDetail(row)}
              />
            )}
            <Text
              as="p"
              font="main-ui-body"
              color="text-03"
              maxLines={1}
              overflowTooltip={closedReason(row) === null}
            >
              {runDetail(row)}
            </Text>
          </Section>
        </ClosedCell>
      ),
    },
  ];

  if (isLoading && !pages)
    return (
      <Text as="p" font="main-ui-body" color="text-03">
        {t("loading")}
      </Text>
    );
  if (error && !pages)
    return (
      <Text as="p" font="main-ui-body" color="status-error-05">
        {t("loadFailed")}
      </Text>
    );
  if (runs.length === 0)
    return (
      <CustomizeEmpty
        illustration={SvgLongWait}
        title={t("empty.title")}
        description={t("empty.description")}
      />
    );

  return (
    <Section gap={2} alignItems="stretch" height="auto">
      <Section flexDirection="row" justifyContent="end" height="auto">
        <Button
          prominence="tertiary"
          size="sm"
          disabled={markingViewed || !hasUnviewed}
          onClick={() => void markAllViewed()}
        >
          {t("markAllViewed")}
        </Button>
      </Section>
      <Table
        label={t("label")}
        items={rows}
        columns={columns}
        getRowId={(row) => row.id}
        pageSize={false}
        onRowClick={(row) => {
          if (row.chat_session_id)
            appPosition.openScheduledRun(taskId, row.chat_session_id);
        }}
        canClickRow={(row) => Boolean(row.chat_session_id)}
        getRowLabel={(row) =>
          t("open", { time: timeFormat.absolute(row.started_at) })
        }
      />
      {loadMoreCursor && (
        <Section height="auto">
          <Button
            prominence="secondary"
            disabled={loadingMore}
            onClick={() => void loadMore()}
          >
            {t("loadMore")}
          </Button>
        </Section>
      )}
    </Section>
  );
}
