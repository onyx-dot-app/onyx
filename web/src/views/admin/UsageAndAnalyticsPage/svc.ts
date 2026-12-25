/** API helpers for the Workspace Analytics page. */

import type {
  GenerateUsageReportParams,
  UsageReportName,
} from "@onyx-ai/shared/api";
import type { ErrorResponseBody } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import { ReportPeriod } from "@/views/admin/UsageAndAnalyticsPage/types";

const USAGE_REPORT_URL = SWR_KEYS.usageReport;

export function usageReportDownloadUrl(reportName: string): string {
  return `${USAGE_REPORT_URL}/${reportName}`;
}

async function throwOnError(res: Response, fallback: string): Promise<void> {
  if (res.ok) return;
  const detail: ErrorResponseBody | null = await res
    .json()
    .catch((parseError: unknown) => {
      console.error("Usage report error response was not JSON:", parseError);
      return null;
    });
  throw new Error(detail?.detail ?? `${fallback}: ${res.statusText}`);
}

/** Gives the report a name. A blank name removes it. */
export async function renameUsageReport(
  reportName: string,
  displayName: string
): Promise<void> {
  const body: UsageReportName = { display_name: displayName };
  const res = await fetch(usageReportDownloadUrl(reportName), {
    method: "PATCH",
    credentials: "include",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  await throwOnError(res, "Failed to rename the report");
}

/** Deletes the report and its ZIP file. */
export async function deleteUsageReport(reportName: string): Promise<void> {
  const res = await fetch(usageReportDownloadUrl(reportName), {
    method: "DELETE",
    credentials: "include",
  });
  await throwOnError(res, "Failed to delete the report");
}

/** Cancels a report that waits or builds. */
export async function cancelUsageReport(reportId: string): Promise<void> {
  const res = await fetch(`/api/admin/usage-report-jobs/${reportId}`, {
    method: "DELETE",
    credentials: "include",
  });
  await throwOnError(res, "Failed to cancel the report");
}

/** Starts a report build and returns the id used to recognise it in the list. */
export async function generateUsageReport(
  period: ReportPeriod,
  signal: AbortSignal
): Promise<string> {
  const reportId = crypto.randomUUID();
  const body: GenerateUsageReportParams = {
    period_from: period.range ? period.range.from.toISOString() : null,
    period_to: period.range ? period.range.to.toISOString() : null,
    report_id: reportId,
  };
  const res = await fetch(USAGE_REPORT_URL, {
    method: "POST",
    credentials: "include",
    signal,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  await throwOnError(res, "Failed to start report generation");
  return reportId;
}
