"use client";

import { IconLoader } from "@opal/loaders";
import React, {
  useDeferredValue,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { useLocale, useTranslations } from "next-intl";
import { startOfDay, subDays } from "date-fns";
import useSWR, { useSWRConfig } from "swr";
import {
  AttachmentItemButton,
  Button,
  Calendar,
  Card,
  Dropdown,
  Text,
  useCreateModal,
  type DropdownMenuItem,
  type DropdownView,
} from "@opal/components";
import { useSearchableGrid } from "@opal/hooks";
import { ConfirmationModalLayout, Section, toast } from "@opal/layouts";
import { PageLoader } from "@opal/loaders";
import {
  SvgCalendar,
  SvgChevronLeft,
  SvgDownload,
  SvgDownloadCloud,
  SvgNotificationBubble,
  SvgSpreadsheetFile,
  SvgTrash,
  SvgX,
} from "@opal/icons";
import { humanReadableFormat, humanReadableFormatWithTime } from "@opal/time";
import {
  GridSearchInput,
  LoadFailed,
  SearchableListBody,
} from "@/lib/common/components";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import type { UsageReportJob, UsageReportMetadata } from "@onyx-ai/shared/api";
import { ReportPeriod } from "@/views/admin/UsageAndAnalyticsPage/types";
import {
  deleteUsageReport,
  generateUsageReport,
  cancelUsageReport,
  renameUsageReport,
  usageReportDownloadUrl,
} from "@/views/admin/UsageAndAnalyticsPage/svc";

function presetPeriod(days: number): ReportPeriod {
  const to = startOfDay(new Date());
  return { range: { from: subDays(to, days - 1), to } };
}

const POLL_INTERVAL_MS = 3_000;

function isOpen(job: UsageReportJob): boolean {
  return job.status === "PENDING" || job.status === "STARTED";
}

function periodLabel(
  report: Pick<UsageReportMetadata, "period_from" | "period_to">,
  allTimeLabel: string,
  locale: string
): string {
  return report.period_from
    ? `${humanReadableFormat(report.period_from, locale)} – ${humanReadableFormat(
        report.period_to ?? report.period_from,
        locale
      )}`
    : allTimeLabel;
}

interface PendingReportRowProps {
  job: UsageReportJob;
}

/**
 * A report that still builds: the row of the report, with a loader for its
 * icon. Its button cancels the build. A job from an earlier release does not
 * say what was asked for, so its row has no text.
 */
function PendingReportRow({ job }: PendingReportRowProps) {
  const t = useTranslations("admin.analytics");
  const locale = useLocale();
  const { mutate } = useSWRConfig();
  const [cancelling, setCancelling] = useState(false);

  async function cancel() {
    setCancelling(true);
    try {
      await cancelUsageReport(job.report_id);
    } catch (error) {
      console.error("Failed to cancel the usage report:", error);
      toast.error(t("reports.toasts.cancelFailed"));
    } finally {
      // Also after a failure: the report can be ready by now.
      await mutate(SWR_KEYS.usageReportJobs);
      setCancelling(false);
    }
  }

  const cancelButton = (
    <Button
      icon={SvgX}
      prominence="tertiary"
      tooltip={t("reports.pendingRow.cancelButton.tooltip")}
      tooltipSide="end"
      aria-label={t("reports.pendingRow.cancelButton.tooltip")}
      disabled={cancelling}
      onClick={() => void cancel()}
    />
  );

  if (!job.request) {
    return (
      <AttachmentItemButton
        loading
        prominence="secondary"
        icon={IconLoader}
        rightChildren={cancelButton}
        data-testid="pending-report-row"
      />
    );
  }
  return (
    <AttachmentItemButton
      prominence="secondary"
      icon={IconLoader}
      title={periodLabel(
        job.request,
        t("reports.period.allTime.label"),
        locale
      )}
      description={t("reports.row.description", {
        requestor: requestorOf(
          job.request,
          t("reports.row.systemRequestor.label")
        ),
        time: humanReadableFormatWithTime(job.time_created, locale),
      })}
      rightChildren={cancelButton}
      data-testid="pending-report-row"
    />
  );
}

function requestorOf(
  report: Pick<UsageReportMetadata, "requestor">,
  systemLabel: string
): string {
  return report.requestor ?? systemLabel;
}

interface ReportRowProps {
  report: UsageReportMetadata;
  justArrived: boolean;
  /** Called after the report is deleted, when its row and its buttons are gone. */
  onDeleted?: () => void;
}

/**
 * A finished report. Its download button saves the ZIP, its title takes a
 * name, and its trash button deletes the report. The row itself does nothing.
 */
function ReportRow({ report, justArrived, onDeleted }: ReportRowProps) {
  const t = useTranslations("admin.analytics");
  const locale = useLocale();
  const { mutate } = useSWRConfig();
  const deleteModal = useCreateModal();
  const [deleting, setDeleting] = useState(false);
  const period = periodLabel(report, t("reports.period.allTime.label"), locale);
  const label = report.display_name ?? period;
  const downloadLabel = t("reports.row.downloadButton.ariaLabel", { label });
  const downloadUrl = usageReportDownloadUrl(report.report_name);

  // One rename at a time, in the order of the edits. Two requests that are
  // open together can arrive in the other order, and the older name would
  // stay.
  const renames = useRef<Promise<void>>(Promise.resolve());
  async function rename(next: string) {
    const earlier = renames.current;
    const sent = earlier.then(() =>
      renameUsageReport(report.report_name, next)
    );
    // A rename that fails must not stop the ones after it.
    renames.current = sent.catch(() => undefined);
    try {
      await sent;
      await mutate(SWR_KEYS.usageReport);
    } catch (error) {
      console.error("Failed to rename the usage report:", error);
      toast.error(t("reports.toasts.renameFailed"));
    }
  }

  async function remove() {
    setDeleting(true);
    try {
      await deleteUsageReport(report.report_name);
      await mutate(SWR_KEYS.usageReport);
      deleteModal.toggle(false);
      onDeleted?.();
    } catch (error) {
      console.error("Failed to delete the usage report:", error);
      toast.error(t("reports.toasts.deleteFailed"));
    } finally {
      setDeleting(false);
    }
  }

  return (
    <div
      className={
        justArrived
          ? "motion-safe:animate-in motion-safe:fade-in motion-safe:slide-in-from-top-2 motion-safe:duration-500"
          : undefined
      }
    >
      <deleteModal.Provider>
        <ConfirmationModalLayout
          icon={SvgTrash}
          title={t("reports.delete.confirm.title")}
          onClose={() => deleteModal.toggle(false)}
          submit={
            <Button
              variant="danger"
              disabled={deleting}
              onClick={() => void remove()}
            >
              {deleting
                ? t("reports.delete.confirm.submitting")
                : t("reports.delete.confirm.submit")}
            </Button>
          }
        >
          <Text as="p" font="main-ui-body" color="text-05">
            {t("reports.delete.confirm.description", { name: label })}
          </Text>
        </ConfirmationModalLayout>
      </deleteModal.Provider>
      <AttachmentItemButton
        prominence="secondary"
        icon={SvgSpreadsheetFile}
        title={label}
        editable
        onTitleChange={rename}
        description={t("reports.row.description", {
          requestor: requestorOf(
            report,
            t("reports.row.systemRequestor.label")
          ),
          time: humanReadableFormatWithTime(report.time_created, locale),
        })}
        centerChildren={
          // The dot of an unread notification: the report that this admin
          // requested in this visit arrived.
          justArrived ? (
            <Section alignItems="end">
              <SvgNotificationBubble size={6} />
            </Section>
          ) : undefined
        }
        // Lets the search field and the arrow keys find the row's download
        // button.
        data-usage-report=""
        rightChildren={
          // The default button size is as tall as the action slot.
          <Section flexDirection="row" gap={0} width="fit">
            <Button
              icon={SvgDownload}
              prominence="tertiary"
              tooltip={t("reports.row.downloadButton.tooltip")}
              aria-label={downloadLabel}
              href={downloadUrl}
              // A file, not a page: without this the router opens the URL.
              // The server names the file, from the report's name.
              download
            />
            <Button
              icon={SvgTrash}
              prominence="tertiary"
              tooltip={t("reports.row.deleteButton.tooltip")}
              tooltipSide="end"
              interaction={deleteModal.isOpen ? "hover" : "rest"}
              aria-label={t("reports.row.deleteButton.ariaLabel", { label })}
              onClick={() => deleteModal.toggle(true)}
            />
          </Section>
        }
      />
    </div>
  );
}

interface GenerateReportMenuProps {
  /** A report that this admin asked for is starting or building. */
  disabled: boolean;
  onGenerate: (period: ReportPeriod) => void;
}

function GenerateReportMenu({ disabled, onGenerate }: GenerateReportMenuProps) {
  const t = useTranslations("admin.analytics");
  const [open, setOpen] = useState(false);
  const calendarRef = useRef<HTMLDivElement>(null);
  const [pendingStart, setPendingStart] = useState<Date | undefined>(undefined);
  const [draftRange, setDraftRange] = useState<
    { from: Date; to?: Date } | undefined
  >(undefined);

  const allTimeLabel = t("reports.period.allTime.label");
  const presetDays: { label: string; days: number }[] = [
    { label: t("reports.period.today.label"), days: 1 },
    { label: t("reports.period.last7Days.label"), days: 7 },
    { label: t("reports.period.last30Days.label"), days: 30 },
    { label: t("reports.period.last3Months.label"), days: 90 },
  ];

  function reset() {
    setPendingStart(undefined);
    setDraftRange(undefined);
  }

  const calendarView: DropdownView = {
    items: [
      {
        kind: "action",
        id: "back",
        icon: SvgChevronLeft,
        title: t("reports.period.custom.label"),
        onSelect: (views) => {
          reset();
          views.pop();
        },
      },
      {
        kind: "custom",
        id: "calendar",
        keepOpen: true,
        // ArrowRight steps into the calendar; its days take the keyboard
        // from there.
        onSecondary: () =>
          calendarRef.current?.querySelector("button")?.focus(),
        render: ({ props }) => (
          <div
            {...props}
            role="menuitem"
            tabIndex={-1}
            ref={calendarRef}
            // Escape from a focused day closes the list.
            onKeyDown={(e) => {
              if (e.key === "Escape") {
                setOpen(false);
                reset();
              }
            }}
          >
            <Section
              flexDirection="column"
              justifyContent="start"
              alignItems="stretch"
              gap={0.25}
              padding={0.5}
              width="full"
              height="fit"
            >
              <Text font="secondary-body" color="text-03">
                {pendingStart
                  ? t("reports.calendar.pickEnd.label")
                  : t("reports.calendar.pickStart.label")}
              </Text>
              <Calendar
                mode="range"
                selected={draftRange}
                onDayClick={(day) => {
                  if (!pendingStart) {
                    setDraftRange({ from: day });
                    setPendingStart(day);
                    return;
                  }
                  const from = day < pendingStart ? day : pendingStart;
                  const to = day < pendingStart ? pendingStart : day;
                  onGenerate({ range: { from, to } });
                  setOpen(false);
                  reset();
                }}
                numberOfMonths={1}
                disabled={(date) => date > new Date()}
              />
            </Section>
          </div>
        ),
      },
    ],
  };
  const items: DropdownMenuItem[] = [
    ...presetDays.map(
      (preset): DropdownMenuItem => ({
        kind: "action",
        id: `preset-${preset.days}`,
        title: preset.label,
        onSelect: () => onGenerate(presetPeriod(preset.days)),
      })
    ),
    {
      kind: "action",
      id: "all-time",
      title: allTimeLabel,
      onSelect: () => onGenerate({}),
    },
    {
      kind: "group",
      items: [
        {
          kind: "action",
          id: "custom",
          icon: SvgCalendar,
          title: t("reports.period.custom.label"),
          onSelect: (views) => views.push("calendar"),
        },
      ],
    },
  ];

  return (
    <Dropdown
      width={80}
      align="end"
      open={open}
      onOpenChange={(nextOpen) => {
        setOpen(nextOpen);
        if (!nextOpen) reset();
      }}
    >
      <Dropdown.Trigger asChild>
        <Button
          rightIcon={SvgDownloadCloud}
          prominence="internal"
          interaction={open ? "active" : "rest"}
          disabled={disabled}
          tooltip={
            disabled ? t("reports.generateButton.pendingTooltip") : undefined
          }
        >
          {t("reports.generateButton.label")}
        </Button>
      </Dropdown.Trigger>
      <Dropdown.Data
        label={t("reports.generateButton.label")}
        items={items}
        views={{ calendar: calendarView }}
      />
    </Dropdown>
  );
}

export default function UsageReports() {
  const locale = useLocale();
  const t = useTranslations("admin.analytics");
  const [rawQuery, setQuery] = useState("");
  const query = useDeferredValue(rawQuery).trim().toLowerCase();
  const search = useSearchableGrid({
    query: rawQuery,
    setQuery,
    itemSelector: "[data-usage-report] a",
  });
  const { gridRef } = search;
  // The tab's own focus on mount is lost on a click: the tab opens on mouse
  // down, and the browser then moves focus to the tab. A frame later the
  // click is over. A tab that the keyboard reached keeps focus, so the arrow
  // keys still move along the tabs.
  useEffect(() => {
    const frame = requestAnimationFrame(() => {
      if (!document.activeElement?.matches('[role="tab"]:focus-visible'))
        search.focusSearch();
    });
    return () => cancelAnimationFrame(frame);
    // Once, when the tab mounts.
  }, []);
  const [requesting, setRequesting] = useState(false);
  const [requestedReportId, setRequestedReportId] = useState<string | null>(
    null
  );
  const [arrivedReportName, setArrivedReportName] = useState<string | null>(
    null
  );
  const abortRef = useRef<AbortController | null>(null);

  const { mutate: mutateKey } = useSWRConfig();
  // A worker records the report in the transaction that deletes its job, so
  // reports read after a jobs response include every job that response lacks.
  // Read reports again after the first jobs read of a visit and when an open
  // job ends. A forced read also drops any older reports read in flight.
  const visitReadJobsRef = useRef(false);
  const openJobIdsRef = useRef<Set<string>>(new Set());
  const {
    data: jobs,
    error: jobsError,
    isLoading: jobsLoading,
    mutate: mutateJobs,
  } = useSWR<UsageReportJob[]>(SWR_KEYS.usageReportJobs, errorHandlingFetcher, {
    // The mount effect reads jobs, so cached jobs never replace a fresh read.
    revalidateOnMount: false,
    refreshInterval: (latest) => (latest?.some(isOpen) ? POLL_INTERVAL_MS : 0),
    onSuccess: (latest) => {
      const open = new Set(latest.filter(isOpen).map((job) => job.report_id));
      const ended = [...openJobIdsRef.current].some((id) => !open.has(id));
      openJobIdsRef.current = open;
      if (visitReadJobsRef.current && !ended) return;
      visitReadJobsRef.current = true;
      void mutateKey(SWR_KEYS.usageReport).catch((error: unknown) => {
        console.error("Failed to refresh the usage report list:", error);
      });
    },
  });
  useEffect(() => {
    void mutateJobs();
    return () => {
      // A back navigation can show this page again with its state kept.
      visitReadJobsRef.current = false;
    };
  }, [mutateJobs]);
  // Only the admin's own request blocks Generate. Jobs of other admins, or
  // from before a reload, show as rows but do not block a new request.
  const pending = (jobs ?? []).some(
    (job) => job.report_id === requestedReportId && isOpen(job)
  );
  const {
    data: reports,
    error: listError,
    mutate,
  } = useSWR<UsageReportMetadata[]>(
    SWR_KEYS.usageReport,
    errorHandlingFetcher,
    {
      // Reports load only after a jobs read, from the jobs onSuccess above.
      revalidateOnMount: false,
    }
  );
  const listLoading = !reports && !listError;

  useEffect(() => {
    if (listError) console.error("Failed to load usage reports:", listError);
  }, [listError]);

  useEffect(() => {
    if (!requestedReportId) return;
    const completed = reports?.find((report) =>
      report.report_name.includes(requestedReportId)
    );
    if (completed) {
      setRequestedReportId(null);
      setArrivedReportName(completed.report_name);
    } else if (
      jobs?.some(
        (job) => job.report_id === requestedReportId && job.status === "FAILURE"
      )
    ) {
      setRequestedReportId(null);
      toast.error(t("reports.failedRow.title"));
    }
  }, [reports, jobs, requestedReportId, t]);

  useEffect(() => () => abortRef.current?.abort(), []);

  async function requestReport(period: ReportPeriod): Promise<void> {
    setRequesting(true);
    const abort = new AbortController();
    abortRef.current = abort;
    try {
      const reportId = await generateUsageReport(period, abort.signal);
      setRequestedReportId(reportId);
      setArrivedReportName(null);
      // Generation already started, so a failed refresh must not surface as
      // "failed to start report generation". Keep the button disabled until
      // the job list shows the new job. Read reports after jobs, as above.
      try {
        await mutateJobs();
        await mutate();
      } catch (error) {
        console.error("Failed to refresh the usage report list:", error);
      }
    } catch (error) {
      if (abort.signal.aborted) return;
      console.error("Failed to start usage report generation:", error);
      const message =
        error instanceof Error
          ? error.message
          : t("reports.toasts.unknownError");
      toast.error(t("reports.toasts.startFailed", { message }));
      return;
    } finally {
      if (!abort.signal.aborted) setRequesting(false);
    }
  }

  const orderedReports = useMemo(
    () =>
      [...(reports ?? [])].sort(
        (left, right) =>
          new Date(right.time_created).getTime() -
          new Date(left.time_created).getTime()
      ),
    [reports]
  );
  const allTimeLabel = t("reports.period.allTime.label");
  const systemLabel = t("reports.row.systemRequestor.label");
  // A report matches on its name, its period, its requestor or the time that it finished.
  // The text is made one time for each list, not at each key that is typed.
  // A query has no line break, so it cannot match across two fields.
  const searchableReports = useMemo(
    () =>
      orderedReports.map((report) => ({
        report,
        text: [
          report.display_name ?? "",
          periodLabel(report, allTimeLabel, locale),
          requestorOf(report, systemLabel),
          humanReadableFormatWithTime(report.time_created, locale),
        ]
          .join("\n")
          .toLowerCase(),
      })),
    [orderedReports, allTimeLabel, systemLabel, locale]
  );
  const matchingReports = searchableReports
    .filter(({ text }) => text.includes(query))
    .map(({ report }) => report);
  // Jobs are not reports, so they show only when no search is typed.
  const shownJobs =
    query === ""
      ? (jobs ?? []).filter((job) => job.status === "FAILURE" || isOpen(job))
      : [];

  return (
    // The layout of the access token list in the user's settings.
    <Card border="solid" padding={1} rounding={4}>
      <Section alignItems="stretch" gap={0} height="fit">
        {/* The unread dot has no text, so a screen reader gets the news here. */}
        <span role="status" className="sr-only">
          {arrivedReportName ? t("reports.row.arrivedStatus") : ""}
        </span>
        <Section flexDirection="row" padding={1} gap={2} height="fit">
          <GridSearchInput
            search={search}
            value={rawQuery}
            onChange={setQuery}
            item={t("reports.search.item")}
            variant="internal"
          />
          <Section width="fit" shrink={false}>
            <GenerateReportMenu
              disabled={requesting || pending}
              onGenerate={(period) => void requestReport(period)}
            />
          </Section>
        </Section>

        {listError || jobsError ? (
          <LoadFailed item={t("reports.search.item")} fillPage={false} />
        ) : listLoading || jobsLoading ? (
          <PageLoader />
        ) : (
          <SearchableListBody
            query={rawQuery}
            hasMatches={matchingReports.length > 0 || shownJobs.length > 0}
            item={t("reports.search.item")}
            emptyDescription={t("reports.empty.description")}
            fillPage={false}
          >
            <Section
              ref={gridRef}
              flexDirection="column"
              justifyContent="start"
              alignItems="stretch"
              gap={1}
              width="full"
              height="fit"
            >
              {shownJobs.map((job) =>
                job.status === "FAILURE" ? (
                  <AttachmentItemButton
                    key={job.report_id}
                    variant="danger"
                    prominence="secondary"
                    border="solid"
                    borderColor="error"
                    icon={SvgX}
                    title={t("reports.failedRow.title")}
                    description={t("reports.failedRow.description", {
                      time: humanReadableFormatWithTime(
                        job.time_created,
                        locale
                      ),
                    })}
                  />
                ) : (
                  <PendingReportRow key={job.report_id} job={job} />
                )
              )}
              {matchingReports.map((report) => (
                <ReportRow
                  key={report.report_name}
                  report={report}
                  justArrived={report.report_name === arrivedReportName}
                  // The trash button that had the focus is gone.
                  onDeleted={() => search.focusSearch()}
                />
              ))}
            </Section>
          </SearchableListBody>
        )}
      </Section>
    </Card>
  );
}
