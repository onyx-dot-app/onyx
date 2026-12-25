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
import { Form, Formik } from "formik";
import * as Yup from "yup";
import useSWR, { useSWRConfig } from "swr";
import {
  AttachmentItemButton,
  Button,
  Card,
  InputDateRangePicker,
  InputTypeIn,
  MessageCard,
  Text,
  rangeForInclusiveDays,
  useCreateModal,
  type DateRange,
} from "@opal/components";
import { useSearchableGrid } from "@opal/hooks";
import {
  ConfirmationModalLayout,
  InputVertical,
  Section,
  toast,
} from "@opal/layouts";
import { PageLoader } from "@opal/loaders";
import {
  SvgDownload,
  SvgDownloadCloud,
  SvgSpreadsheetFile,
  SvgTrash,
  SvgX,
} from "@opal/icons";
import { humanReadableFormat, humanReadableFormatWithTime } from "@opal/time";
import { GridSearchInput, SearchableListBody } from "@/lib/common/components";
import { downloadFile } from "@/lib/download";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import type { UsageReportMetadata } from "@onyx-ai/shared/api";
import {
  ReportPeriod,
  UsageReportJob,
} from "@/views/admin/UsageAndAnalyticsPage/types";
import {
  deleteUsageReport,
  generateUsageReport,
  renameUsageReport,
  usageReportDownloadUrl,
} from "@/views/admin/UsageAndAnalyticsPage/svc";

const POLL_INTERVAL_MS = 3_000;
// The backend's limit on a report name.
const REPORT_NAME_MAX_LENGTH = 100;

function isOpen(job: UsageReportJob): boolean {
  return job.status === "PENDING" || job.status === "STARTED";
}

function periodLabel(
  report: UsageReportMetadata,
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

function PendingReportRow() {
  const t = useTranslations("admin.analytics");
  return (
    <AttachmentItemButton
      prominence="secondary"
      icon={SvgSpreadsheetFile}
      title={t("reports.pendingRow.title")}
      description={t("reports.pendingRow.slowDescription")}
      rightChildren={
        <IconLoader
          size={16}
          className="shrink-0 animate-spin stroke-text-03 motion-reduce:animate-none"
        />
      }
      data-testid="pending-report-row"
    />
  );
}

function requestorOf(report: UsageReportMetadata, systemLabel: string): string {
  return report.requestor ?? systemLabel;
}

interface ReportRowProps {
  report: UsageReportMetadata;
  justArrived: boolean;
}

/**
 * A finished report. A click on the row or on its download button downloads
 * it. The title takes a name, and the trash button deletes the report.
 */
function ReportRow({ report, justArrived }: ReportRowProps) {
  const t = useTranslations("admin.analytics");
  const locale = useLocale();
  const { mutate } = useSWRConfig();
  const deleteModal = useCreateModal();
  const [deleting, setDeleting] = useState(false);
  const period = periodLabel(report, t("reports.period.allTime.label"), locale);
  const label = report.display_name ?? period;
  const downloadLabel = t("reports.row.downloadButton.ariaLabel", { label });
  const downloadUrl = usageReportDownloadUrl(report.report_name);
  const details = {
    requestor: requestorOf(report, t("reports.row.systemRequestor.label")),
    time: humanReadableFormatWithTime(report.time_created, locale),
  };
  const description = report.display_name
    ? t("reports.row.namedDescription", { period, ...details })
    : t("reports.row.description", details);

  async function rename(next: string) {
    try {
      await renameUsageReport(report.report_name, next);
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
        description={description}
        aria-label={downloadLabel}
        // The label names only the period, so two reports of one period need this.
        aria-description={description}
        onClick={() => downloadFile(report.report_name, { url: downloadUrl })}
        // Lets the search field and the arrow keys find the row.
        data-usage-report=""
        rightChildren={
          // The default button size is as tall as the action slot.
          <Section flexDirection="row" gap={0} width="fit">
            <Button
              // The row does the same, so the row is the tab stop.
              tabIndex={-1}
              icon={SvgDownload}
              prominence="tertiary"
              tooltip={t("reports.row.downloadButton.tooltip")}
              aria-label={downloadLabel}
              href={downloadUrl}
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

interface GenerateReportButtonProps {
  disabled: boolean;
  pending: boolean;
  /** Starts the build. Resolves to false when the request failed. */
  onGenerate: (period: ReportPeriod, displayName: string) => Promise<boolean>;
}

interface GenerateReportValues {
  name: string;
  /** No range is all time. */
  range: DateRange;
}

/**
 * The Generate Report button, and the modal that sets the report's name and
 * period. The name starts as one made from the period and follows the period
 * until the admin changes it.
 */
function GenerateReportButton({
  disabled,
  pending,
  onGenerate,
}: GenerateReportButtonProps) {
  const t = useTranslations("admin.analytics");
  const locale = useLocale();
  const modal = useCreateModal();

  function defaultName(range: DateRange): string {
    return t("reports.generateModal.name.default", {
      period: range
        ? `${humanReadableFormat(range.from.toISOString(), locale)} – ${humanReadableFormat(
            range.to.toISOString(),
            locale
          )}`
        : t("reports.period.allTime.label"),
    });
  }

  const initialRange = rangeForInclusiveDays(30);
  return (
    <>
      <modal.Provider>
        <Formik<GenerateReportValues>
          initialValues={{
            name: defaultName(initialRange),
            range: initialRange,
          }}
          validationSchema={Yup.object({
            name: Yup.string().trim().required().max(REPORT_NAME_MAX_LENGTH),
          })}
          validateOnMount
          onSubmit={async (values, { resetForm }) => {
            const started = await onGenerate(
              values.range ? { range: values.range } : {},
              values.name.trim()
            );
            if (!started) return;
            modal.toggle(false);
            resetForm();
          }}
        >
          {({
            values,
            handleChange,
            handleBlur,
            setFieldValue,
            submitForm,
            isSubmitting,
            isValid,
            touched,
            errors,
          }) => (
            <Form>
              <ConfirmationModalLayout
                icon={SvgDownloadCloud}
                title={t("reports.generateButton.label")}
                description={t("reports.generateModal.description")}
                onClose={() => modal.toggle(false)}
                submit={
                  <Button
                    disabled={isSubmitting || !isValid}
                    onClick={() => void submitForm()}
                  >
                    {isSubmitting
                      ? t("reports.generateModal.submit.pendingLabel")
                      : t("reports.generateModal.submit.label")}
                  </Button>
                }
              >
                <Section gap={4} alignItems="stretch">
                  <InputVertical
                    withLabel="name"
                    title={t("reports.generateModal.name.title")}
                  >
                    <InputTypeIn
                      name="name"
                      placeholder={t("reports.generateModal.name.placeholder")}
                      value={values.name}
                      maxLength={REPORT_NAME_MAX_LENGTH}
                      onChange={handleChange}
                      onBlur={handleBlur}
                      variant={
                        touched.name && errors.name ? "error" : undefined
                      }
                    />
                  </InputVertical>
                  <InputVertical
                    title={t("reports.generateModal.period.title")}
                  >
                    <InputDateRangePicker
                      allTime
                      value={values.range}
                      onValueChange={(range) => {
                        // A name that the admin did not change follows the period.
                        if (values.name === defaultName(values.range)) {
                          void setFieldValue("name", defaultName(range));
                        }
                        void setFieldValue("range", range);
                      }}
                    />
                  </InputVertical>
                </Section>
              </ConfirmationModalLayout>
            </Form>
          )}
        </Formik>
      </modal.Provider>
      <Button
        rightIcon={SvgDownloadCloud}
        prominence="internal"
        interaction={modal.isOpen ? "active" : "rest"}
        disabled={disabled}
        onClick={() => modal.toggle(true)}
      >
        {pending
          ? t("reports.generateButton.pendingLabel")
          : t("reports.generateButton.label")}
      </Button>
    </>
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
    itemSelector: "[data-usage-report]",
  });
  const { gridRef } = search;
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

  async function requestReport(
    period: ReportPeriod,
    displayName: string
  ): Promise<boolean> {
    setRequesting(true);
    const abort = new AbortController();
    abortRef.current = abort;
    try {
      const reportId = await generateUsageReport(
        period,
        displayName,
        abort.signal
      );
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
      if (abort.signal.aborted) return false;
      console.error("Failed to start usage report generation:", error);
      const message =
        error instanceof Error
          ? error.message
          : t("reports.toasts.unknownError");
      toast.error(t("reports.toasts.startFailed", { message }));
      return false;
    } finally {
      if (!abort.signal.aborted) setRequesting(false);
    }
    return true;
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
  // A report matches on its period, its requestor or the time that it finished.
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
        <Section flexDirection="row" padding={1} gap={2} height="fit">
          <GridSearchInput
            search={search}
            value={rawQuery}
            onChange={setQuery}
            item={t("reports.search.item")}
            variant="internal"
          />
          {/* No gap: the open modal's form is a second child with no size. */}
          <Section width="fit" shrink={false} gap={0}>
            <GenerateReportButton
              disabled={requesting || pending}
              pending={pending}
              onGenerate={requestReport}
            />
          </Section>
        </Section>

        {listError || jobsError ? (
          <MessageCard
            variant="error"
            icon={SvgX}
            title={t("reports.listError.title")}
          />
        ) : listLoading || jobsLoading ? (
          <PageLoader />
        ) : (
          <SearchableListBody
            query={rawQuery}
            hasMatches={matchingReports.length > 0 || shownJobs.length > 0}
            item={t("reports.search.item")}
            emptyDescription={t("reports.empty.description")}
            quiet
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
                  <MessageCard
                    key={job.report_id}
                    variant="error"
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
                  <PendingReportRow key={job.report_id} />
                )
              )}
              {matchingReports.map((report) => (
                <ReportRow
                  key={report.report_name}
                  report={report}
                  justArrived={report.report_name === arrivedReportName}
                />
              ))}
            </Section>
          </SearchableListBody>
        )}
      </Section>
    </Card>
  );
}
