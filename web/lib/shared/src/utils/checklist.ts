type ChecklistStep = {
  step: string;
  status: "pending" | "in_progress" | "completed";
};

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

/** The last accepted snapshot on a single response, including an explicit empty plan. */
export function responseChecklist(
  packets: readonly { obj: ActivityPacket }[]
): ChecklistStep[] | null {
  for (let j = packets.length - 1; j >= 0; j--) {
    const obj = packets[j]?.obj;
    if (
      obj?.type !== "custom_tool_delta" ||
      obj.tool_name !== "update_plan" ||
      obj.response_type !== "checklist" ||
      obj.error
    )
      continue;
    const data = obj.data;
    if (
      data &&
      typeof data === "object" &&
      "plan" in data &&
      Array.isArray(data.plan) &&
      data.plan.every(isChecklistStep)
    ) {
      return data.plan;
    }
  }
  return null;
}

export function latestChecklist(
  messages: readonly {
    messageId?: number;
    nodeId?: number;
    packets?: readonly { obj: ActivityPacket }[] | null;
  }[],
  goal?: {
    tip_message_id: number;
    status: string;
    checklist?: { plan: ChecklistStep[] } | null;
  } | null
): ChecklistStep[] {
  const tip = messages[messages.length - 1];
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

export function isFailedCustomToolDelta(packet: ActivityPacket): boolean {
  return (
    packet.type === "custom_tool_delta" &&
    Boolean(packet.error || packet.response_type === "error")
  );
}

/** Successful progress updates belong in Activity; errors remain in the timeline. */
export function isActivityToolPacket(packet: ActivityPacket): boolean {
  if (!packet.tool_name || !activityTools.has(packet.tool_name)) return false;
  return (
    packet.type === "custom_tool_start" ||
    packet.type === "custom_tool_args" ||
    (packet.type === "custom_tool_delta" &&
      !packet.error &&
      packet.response_type !== "error")
  );
}
