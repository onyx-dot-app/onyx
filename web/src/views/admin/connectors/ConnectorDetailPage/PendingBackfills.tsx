"use client";

import { windowCoversAllHistory } from "@/lib/connectors/edit/window";
import { useFormatter, useTranslations } from "next-intl";
import { Card, Badge } from "@opal/components";
import { Content, ContentAction, Section } from "@opal/layouts";
import { SvgHistory } from "@opal/icons";
import type { PendingBackfillSnapshot } from "@onyx-ai/shared/api";

export interface PendingBackfillsProps {
  backfills: PendingBackfillSnapshot[];
}

/**
 * The backfills that have not succeeded. An applied edit requests one, and so
 * does an item (e.g. a Slack channel) that Onyx finds later at the source.
 */
export default function PendingBackfills({ backfills }: PendingBackfillsProps) {
  const t = useTranslations("admin.connectorEdit.pendingBackfills");
  const format = useFormatter();
  const dateTime = (value: string) =>
    format.dateTime(new Date(value), {
      dateStyle: "medium",
      timeStyle: "short",
    });

  return (
    <Card border="solid" padding={4} rounding={3}>
      <Section gap={2} alignItems="stretch" height="fit">
        <Content
          font="main-ui-action"
          icon={SvgHistory}
          title={t("title")}
          description={t("description")}
        />
        {backfills.map((backfill) => (
          <ContentAction
            font="main-ui-action"
            key={backfill.request_id}
            title={
              windowCoversAllHistory(backfill.window_start)
                ? t("windowFromStart", { end: dateTime(backfill.window_end) })
                : t("window", {
                    start: dateTime(backfill.window_start),
                    end: dateTime(backfill.window_end),
                  })
            }
            description={
              backfill.attempt_id !== null
                ? t("runningNow")
                : backfill.retry_after === null
                  ? t("waiting")
                  : t("retry", {
                      count: backfill.failure_count,
                      time: dateTime(backfill.retry_after),
                    })
            }
            rightChildren={
              <Section flexDirection="row" gap={1} height="fit" width="fit">
                {backfill.scoped && <Badge title={t("scoped")} color="info" />}
                {/* An API from before this field sends no count. */}
                {typeof backfill.new_parent_count === "number" && (
                  <Badge
                    title={t("newParents", {
                      count: backfill.new_parent_count,
                    })}
                    color="info"
                  />
                )}
                {backfill.failure_count > 0 && (
                  <Badge
                    title={t("failures", { count: backfill.failure_count })}
                    color="pending"
                  />
                )}
              </Section>
            }
          />
        ))}
      </Section>
    </Card>
  );
}
