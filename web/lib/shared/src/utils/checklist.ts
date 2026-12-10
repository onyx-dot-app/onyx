import type { ChatGoal, ChecklistStep } from "@onyx-ai/shared/contracts";

export const IDLE_GOAL_POLL_MS = 60_000;

interface ActivityPacket {
  tool_name?: string;
  type: string;
  response_type?: string;
  data?: unknown;
  error?: unknown;
}

function isChecklistStep(value: unknown): value is ChecklistStep {
  return (
    value !== null &&
    typeof value === "object" &&
    "step" in value &&
    typeof value.step === "string" &&
    "status" in value &&
    (value.status === "pending" ||
      value.status === "in_progress" ||
      value.status === "completed")
  );
}

type ResponsePackets = readonly { obj: ActivityPacket }[];

interface ChecklistRead {
  count: number;
  plan: ChecklistStep[] | null;
}

const reads = new WeakMap<ResponsePackets, ChecklistRead>();

function snapshot(obj: ActivityPacket): ChecklistStep[] | null {
  if (
    obj.type !== "custom_tool_delta" ||
    obj.tool_name !== "update_plan" ||
    obj.response_type !== "checklist" ||
    obj.error
  )
    return null;
  const data = obj.data;
  return data &&
    typeof data === "object" &&
    "plan" in data &&
    Array.isArray(data.plan) &&
    data.plan.every(isChecklistStep)
    ? data.plan
    : null;
}

/** A live stream appends packets. A replacement or replay starts a fresh array. */
export function responseChecklist(
  packets: ResponsePackets
): ChecklistStep[] | null {
  const previous = reads.get(packets);
  const read =
    previous && previous.count <= packets.length
      ? previous
      : { count: 0, plan: null };
  for (; read.count < packets.length; read.count++) {
    read.plan = snapshot(packets[read.count]!.obj) ?? read.plan;
  }
  reads.set(packets, read);
  return read.plan;
}

/** Carry the processed prefix when publishing an immutable packet batch. */
export function appendResponsePackets<T extends { obj: ActivityPacket }>(
  previous: readonly T[],
  batch: readonly T[]
): T[] {
  const next = [...previous, ...batch];
  reads.set(next, {
    count: previous.length,
    plan: responseChecklist(previous),
  });
  return next;
}

export function latestChecklist(
  tip:
    | { messageId?: number; nodeId?: number; packets?: ResponsePackets | null }
    | undefined,
  goal?: Pick<ChatGoal, "tip_message_id" | "status" | "checklist"> | null
): ChecklistStep[] {
  const saved =
    goal &&
    (goal.status === "active" ||
      goal.tip_message_id === (tip?.messageId ?? tip?.nodeId))
      ? goal.checklist?.plan
      : null;
  return responseChecklist(tip?.packets ?? []) ?? saved ?? [];
}

const activityTools = new Set([
  "update_plan",
  "create_goal",
  "get_goal",
  "update_goal",
]);

export const CUSTOM_TOOL_ERROR_RESPONSE_TYPE = "error";

export function isFailedCustomToolDelta(packet: ActivityPacket): boolean {
  return (
    packet.type === "custom_tool_delta" &&
    Boolean(
      packet.error || packet.response_type === CUSTOM_TOOL_ERROR_RESPONSE_TYPE
    )
  );
}

/** Successful progress updates belong in Activity; errors remain in the timeline. */
export function isActivityToolPacket(packet: ActivityPacket): boolean {
  if (!packet.tool_name || !activityTools.has(packet.tool_name)) return false;
  return (
    packet.type === "custom_tool_start" ||
    packet.type === "custom_tool_args" ||
    (packet.type === "custom_tool_delta" && !isFailedCustomToolDelta(packet))
  );
}
