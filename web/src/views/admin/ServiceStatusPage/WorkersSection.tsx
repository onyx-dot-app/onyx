"use client";

import type {
  CeleryQueue,
  CeleryStatus,
  CeleryWorker,
} from "@onyx-ai/shared/api";
import { useEffect } from "react";
import { useLocale, useTranslations } from "next-intl";
import { Badge, Card, Divider, MessageCard, Text } from "@opal/components";
import { Content, Section } from "@opal/layouts";
import { CardLoader } from "@opal/loaders";
import { FetchError } from "@/lib/fetcher";
import { useWorkerStatus } from "@/lib/service-status/hooks";
import ColumnLabels from "@/views/admin/ServiceStatusPage/ColumnLabels";
import { formatAge } from "@/views/admin/ServiceStatusPage/format";

/** Seconds from `at` to the time of the read, so a slow browser clock does not change the ages. */
function secondsBefore(checkedAt: string, at: string): number {
  return (Date.parse(checkedAt) - Date.parse(at)) / 1000;
}

interface QueueRowsProps {
  queues: CeleryQueue[];
  checkedAt: string;
  /** Every worker listed its queues, so a queue with no reader has none. */
  readersKnown: boolean;
}

function QueueRows({ queues, checkedAt, readersKnown }: QueueRowsProps) {
  const t = useTranslations("admin.serviceStatus.workers");
  const locale = useLocale();
  return (
    <Section gap={3} alignItems="stretch" width="full">
      <ColumnLabels
        title={t("waitingTitle")}
        labels={[t("waiting"), t("oldest")]}
        emphasized
      />
      {queues.length === 0 ? (
        <Text as="p" font="secondary-body" color="text-03">
          {t("noneWaiting")}
        </Text>
      ) : (
        <Section gap={2} alignItems="stretch" width="full">
          {queues.map((queue) => (
            <Card
              key={queue.name}
              border="solid"
              rounding={4}
              padding={3}
              data-testid="service-status-queue"
            >
              <Section
                flexDirection="row"
                gap={2}
                alignItems="start"
                width="full"
              >
                <Section
                  gap={0.25}
                  alignItems="start"
                  width="full"
                  className="min-w-0"
                >
                  <Section
                    flexDirection="row"
                    justifyContent="start"
                    gap={0.5}
                    alignItems="center"
                    width="full"
                  >
                    <Text as="p" font="main-ui-action" color="text-04">
                      {queue.name}
                    </Text>
                    {readersKnown && queue.worker_names.length === 0 && (
                      <Badge color="warning" title={t("noReader")} />
                    )}
                  </Section>
                  {queue.waiting_tasks.map((task) => (
                    <Text
                      key={task.task_name}
                      as="p"
                      font="secondary-body"
                      color="text-03"
                      maxLines={1}
                      overflowTooltip
                    >
                      {task.expired_count > 0
                        ? t("taskCountExpired", {
                            task: task.task_name,
                            count: task.count,
                            expired: task.expired_count,
                          })
                        : t("taskCount", {
                            task: task.task_name,
                            count: task.count,
                          })}
                    </Text>
                  ))}
                  {queue.read_count < queue.waiting_count && (
                    <Text as="p" font="secondary-body" color="text-03">
                      {t("readNote", { count: queue.read_count })}
                    </Text>
                  )}
                </Section>
                <Section gap={0.25} alignItems="start" width="full">
                  <Text as="p" font="main-ui-action" color="text-04">
                    {queue.waiting_count.toLocaleString(locale)}
                  </Text>
                </Section>
                <Section gap={0.25} alignItems="start" width="full">
                  {queue.oldest_enqueued_at && (
                    <Text as="p" font="main-ui-action" color="text-04">
                      {formatAge(
                        secondsBefore(checkedAt, queue.oldest_enqueued_at),
                        locale
                      )}
                    </Text>
                  )}
                </Section>
              </Section>
            </Card>
          ))}
        </Section>
      )}
    </Section>
  );
}

interface WorkerRowsProps {
  workers: CeleryWorker[];
  checkedAt: string;
}

function WorkerRows({ workers, checkedAt }: WorkerRowsProps) {
  const t = useTranslations("admin.serviceStatus.workers");
  const locale = useLocale();
  return (
    <Section gap={3} alignItems="stretch" width="full">
      <ColumnLabels
        title={t("workersTitle")}
        labels={[t("running"), t("queues")]}
        emphasized
      />
      <Section gap={2} alignItems="stretch" width="full">
        {workers.map((worker) => (
          <Card
            key={worker.name}
            border="solid"
            rounding={4}
            padding={3}
            data-testid="service-status-worker"
          >
            <Section
              flexDirection="row"
              gap={2}
              alignItems="start"
              width="full"
            >
              {/* Stretched, so a long worker name is cut to the column's width. */}
              <Section
                gap={0.25}
                alignItems="stretch"
                width="full"
                className="min-w-0"
              >
                <Text
                  as="p"
                  font="main-ui-action"
                  color="text-04"
                  maxLines={1}
                  overflowTooltip
                >
                  {worker.name}
                </Text>
                {worker.concurrency !== null && (
                  <Text as="p" font="secondary-body" color="text-03">
                    {t("concurrency", { count: worker.concurrency })}
                  </Text>
                )}
              </Section>
              <Section
                gap={0.25}
                alignItems="start"
                width="full"
                className="min-w-0"
              >
                <Text as="p" font="main-ui-action" color="text-04">
                  {worker.concurrency !== null
                    ? t("runningCount", {
                        running: worker.running.length,
                        concurrency: worker.concurrency,
                      })
                    : worker.running.length.toLocaleString(locale)}
                </Text>
                {worker.running.map((task, index) => (
                  <Text
                    key={index}
                    as="p"
                    font="secondary-body"
                    color="text-03"
                    maxLines={1}
                    overflowTooltip
                  >
                    {task.started_at
                      ? t("runningTask", {
                          task: task.task_name,
                          age: formatAge(
                            secondsBefore(checkedAt, task.started_at),
                            locale
                          ),
                        })
                      : task.task_name}
                  </Text>
                ))}
                {worker.reserved_count > 0 && (
                  <Text as="p" font="secondary-body" color="text-03">
                    {t("reserved", { count: worker.reserved_count })}
                  </Text>
                )}
              </Section>
              <Section
                gap={0.25}
                alignItems="start"
                width="full"
                className="min-w-0"
              >
                {!worker.queues_known && (
                  <Text as="p" font="secondary-body" color="text-03">
                    {t("queuesUnknown")}
                  </Text>
                )}
                {worker.queues.map((queue) => (
                  <Text
                    key={queue}
                    as="p"
                    font="secondary-body"
                    color="text-03"
                    maxLines={1}
                    overflowTooltip
                  >
                    {queue}
                  </Text>
                ))}
              </Section>
            </Section>
          </Card>
        ))}
      </Section>
    </Section>
  );
}

interface WorkersBodyProps {
  status: CeleryStatus;
}

function WorkersBody({ status }: WorkersBodyProps) {
  const t = useTranslations("admin.serviceStatus.workers");
  const locale = useLocale();
  const waiting = status.queues.filter((queue) => queue.waiting_count > 0);
  const late = status.workers.filter((worker) => !worker.queues_known);
  const readersKnown = late.length === 0;
  const unread = readersKnown
    ? waiting.filter((queue) => queue.worker_names.length === 0)
    : [];
  return (
    <Section gap={2} alignItems="stretch" width="full">
      <Text as="p" font="secondary-body" color="text-03">
        {t("summary", {
          workers: status.workers.length,
          queues: waiting.length,
        })}
      </Text>
      {status.workers.length === 0 ? (
        <MessageCard
          variant="warning"
          title={t("noWorkers.title")}
          description={t("noWorkers.description")}
        />
      ) : !readersKnown ? (
        <MessageCard
          variant="warning"
          title={t("late.title")}
          description={t("late.description", {
            workers: new Intl.ListFormat(locale).format(
              late.map((worker) => worker.name)
            ),
          })}
        />
      ) : (
        unread.length > 0 && (
          <MessageCard
            variant="warning"
            title={t("unread.title")}
            description={t("unread.description", {
              queues: new Intl.ListFormat(locale).format(
                unread.map((queue) => queue.name)
              ),
            })}
          />
        )
      )}
      <QueueRows
        queues={waiting}
        checkedAt={status.checked_at}
        readersKnown={readersKnown}
      />
      {status.workers.length > 0 && (
        <>
          <Divider paddingParallel={0} paddingPerpendicular={2} />
          <WorkerRows workers={status.workers} checkedAt={status.checked_at} />
        </>
      )}
    </Section>
  );
}

/** The deployment runs no workers, so the route refuses the read by design. */
export function workersDisabled(error: unknown): boolean {
  return (
    error instanceof FetchError && error.info?.error_code === "FEATURE_DISABLED"
  );
}

interface WorkersSectionProps {
  /** The page's last Refresh of the workers failed. */
  refreshFailed?: boolean;
  /** Called after each successful read. */
  onRead?: () => void;
}

/** The background workers, the queues each one reads, and the tasks that wait for a worker. */
export default function WorkersSection({
  refreshFailed = false,
  onRead,
}: WorkersSectionProps) {
  const t = useTranslations("admin.serviceStatus.workers");
  const locale = useLocale();
  const { data, error } = useWorkerStatus();
  useEffect(() => {
    if (data) onRead?.();
  }, [data, onRead]);
  if (workersDisabled(error)) return null;
  return (
    <Section gap={2} alignItems="stretch" width="full">
      <Content font="main-content-emphasis" title={t("title")} />
      {data && (error || refreshFailed) && (
        <MessageCard
          variant="warning"
          title={t("stale.title")}
          description={t("stale.description", {
            time: new Intl.DateTimeFormat(locale, {
              timeStyle: "medium",
            }).format(new Date(data.checked_at)),
          })}
        />
      )}
      {data ? (
        <WorkersBody status={data} />
      ) : error ? (
        <MessageCard
          variant="error"
          title={t("loadFailed")}
          description={error.info?.detail}
        />
      ) : (
        <CardLoader descriptionLines={2} />
      )}
    </Section>
  );
}
