import { type ComponentProps, useEffect, useMemo } from "react";
import { useTranslations } from "next-intl";
import { Button } from "@opal/components";
import { ContentAction, Section } from "@opal/layouts";
import { SvgClock } from "@opal/icons";
import { useNavigation } from "@opal/navigation";
import {
  type CustomToolPacket,
  type Packet,
  PacketType,
  readCustomToolCall,
} from "@/app/app/services/streamingModels";
import {
  type JsonValue,
  isJsonObject,
  readArray,
  readObject,
  readString,
} from "@/lib/json";
import type { MessageRenderer } from "@/lib/timeline/chat/message/messageComponents/types";
import { SandboxCallContent } from "@/lib/timeline/chat/renderers/sandbox/sandboxCall";
import {
  revalidateScheduledRunViews,
  useScheduledTaskFormat,
} from "@/lib/scheduledTasks/hooks";
import { scheduledTaskHref } from "@/lib/scheduledTasks/paths";
import { approvalStoppedCall } from "@/lib/chat/toolApprovals";

type ScheduleToolKind = "create" | "update" | "delete" | "list" | "runNow";

/** The scheduled task tools of both tool families, by the name the model
 *  calls (backend `scheduled_tasks/shapes.py:SCHEDULE_TOOL_NAMES`). */
const SCHEDULE_TOOLS: ReadonlyMap<string, ScheduleToolKind> = new Map([
  ["CronCreate", "create"],
  ["CronList", "list"],
  ["CronDelete", "delete"],
  ["automations_create", "create"],
  ["automations_update", "update"],
  ["automations_peek", "list"],
  ["automations_run_now", "runNow"],
]);

/** The built-in tools have no tool row, so their start packet has no
 *  `tool_id`. Integration tools use qualified names. */
export function isScheduleToolPacket(packet: Packet): boolean {
  return (
    packet.obj.type === PacketType.CUSTOM_TOOL_START &&
    packet.obj.tool_id == null &&
    SCHEDULE_TOOLS.has(packet.obj.tool_name)
  );
}

/** The fields of a task in a tool result that the step shows. */
interface ScheduleToolTask {
  id: string;
  title: string;
  schedule: string;
  /** ISO 8601 UTC; null when the task does not run again. */
  nextRunTime: string | null;
  /** The task's IANA time zone, in which its schedule runs. */
  timeZone: string;
  /** A paused task runs only after the user turns it on. */
  paused: boolean;
}

type Phase = "running" | "failed" | "canceled" | "done";

type ScheduleToolRendererProps = ComponentProps<
  MessageRenderer<CustomToolPacket, {}>
>;

/** One scheduled task tool call: what it did, and the tasks in its result
 *  with their schedules, next runs and links. */
export function ScheduledTaskToolRenderer({
  packets,
  onComplete,
  renderType,
  stopPacketSeen,
  children,
}: ScheduleToolRendererProps) {
  const t = useTranslations("chat.messages.timeline.scheduledTasks");
  const navigation = useNavigation();
  const timeFormat = useScheduledTaskFormat();
  const call = readCustomToolCall(packets);
  // The result data is a JSON string; a malformed one shows no tasks.
  const { kind, tasks, deletedId, hasResult } = useMemo(() => {
    let kind: ScheduleToolKind = "list";
    let data: JsonValue | undefined = undefined;
    for (const { obj } of packets) {
      if (obj.type === PacketType.CUSTOM_TOOL_START) {
        kind = SCHEDULE_TOOLS.get(obj.tool_name) ?? "list";
      } else if (obj.type === PacketType.CUSTOM_TOOL_DELTA && !obj.error) {
        data = obj.data;
      }
    }
    let result: JsonValue | undefined = data;
    if (typeof data === "string") {
      try {
        result = JSON.parse(data);
      } catch {
        result = undefined;
      }
    }
    const fields = isJsonObject(result) ? result : {};
    const single = readObject(fields, "task", "automation");
    const values: JsonValue[] =
      readArray(fields, "tasks", "automations") ?? (single ? [single] : []);
    return {
      kind,
      tasks: values.flatMap((value): ScheduleToolTask[] => {
        if (!isJsonObject(value)) return [];
        const id = readString(value, "id");
        const title = readString(value, "title");
        const schedule = readString(value, "display_schedule");
        const timeZone = readString(value, "default_timezone");
        return id !== null &&
          title !== null &&
          schedule !== null &&
          timeZone !== null
          ? [
              {
                id,
                title,
                schedule,
                timeZone,
                nextRunTime: readString(value, "next_run_time"),
                paused: readString(value, "schedule_status") === "paused",
              },
            ]
          : [];
      }),
      deletedId: readString(fields, "id"),
      hasResult: data !== undefined,
    };
  }, [packets]);

  useEffect(() => {
    if (call.isComplete) onComplete();
  }, [call.isComplete, onComplete]);

  // A call whose approval did not pass never ran, and a call that a Stop
  // ended before its result has no result.
  const phase: Phase = call.isComplete
    ? call.failed
      ? "failed"
      : hasResult && !approvalStoppedCall(packets)
        ? "done"
        : "canceled"
    : stopPacketSeen
      ? "canceled"
      : "running";

  // A change to a task refreshes the task list and pages once per result.
  const changedIds =
    phase !== "done" || kind === "list"
      ? ""
      : kind === "delete"
        ? (deletedId ?? "")
        : tasks.map((task) => task.id).join(",");
  useEffect(() => {
    if (!changedIds) return;
    void Promise.all(
      changedIds.split(",").map((id) => revalidateScheduledRunViews(id))
    );
  }, [changedIds]);

  const content =
    phase === "done" && kind !== "delete" && tasks.length > 0 ? (
      <SandboxCallContent renderType={renderType}>
        <Section alignItems="stretch" gap={0.5} height="fit">
          {tasks.map((task) => (
            <ContentAction
              key={task.id}
              font="main-ui-action"
              title={task.title}
              description={
                task.paused
                  ? t("task.paused", { schedule: task.schedule })
                  : task.nextRunTime
                    ? t("task.nextRun", {
                        schedule: task.schedule,
                        time: timeFormat.absolute(
                          task.nextRunTime,
                          task.timeZone
                        ),
                        timeZone: task.timeZone,
                      })
                    : t("task.noNextRun", { schedule: task.schedule })
              }
              padding={0.5}
              rightChildren={
                <Button
                  prominence="tertiary"
                  size="sm"
                  {...navigation.linkTo(scheduledTaskHref(task.id))}
                >
                  {t("task.open")}
                </Button>
              }
            />
          ))}
        </Section>
      </SandboxCallContent>
    ) : null;

  return children([
    {
      icon: SvgClock,
      status: t(`${kind}.status`, { phase }),
      supportsCollapsible: true,
      content,
    },
  ]);
}
