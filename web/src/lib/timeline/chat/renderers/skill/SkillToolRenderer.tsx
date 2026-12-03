// Adapted from T3 Code (MIT, github.com/pingdotgg/t3code).

import { type ComponentProps, useEffect } from "react";
import { useTranslations } from "next-intl";
import {
  readCustomToolCall,
  PacketType,
  type CustomToolPacket,
  type Packet,
} from "@/app/app/services/streamingModels";
import type { MessageRenderer } from "@/lib/timeline/chat/message/messageComponents/types";
import { STEP_ICONS } from "@/lib/timeline/icons";

interface SkillTool {
  kind: "read" | "load" | "list";
  /** The argument that names the skill. A list call names none. */
  nameArg: string | null;
}

/** The skill tools by the name the model calls them. Each tool family reads
 *  a skill by its own name. */
const SKILL_TOOLS: ReadonlyMap<string, SkillTool> = new Map([
  ["skills_read", { kind: "read", nameArg: "name" }],
  ["skill", { kind: "read", nameArg: "skill" }],
  ["load_skill", { kind: "load", nameArg: "name" }],
  ["skills_list", { kind: "list", nameArg: null }],
]);

function skillTool(packets: readonly Packet[]): SkillTool | undefined {
  for (const { obj } of packets) {
    if (obj.type === PacketType.CUSTOM_TOOL_START)
      return SKILL_TOOLS.get(obj.tool_name);
  }
  return undefined;
}

/** A call that lists the skills uses none of them. */
export function isSkillListCall(packets: readonly Packet[]): boolean {
  return skillTool(packets)?.kind === "list";
}

export function isSkillToolPacket(packet: Packet): boolean {
  return skillTool([packet]) !== undefined;
}

/** A skill read, load or list as its own step. A read or load title names
 *  the skill, as T3 Code titles a Claude skill call. */
export function SkillToolRenderer({
  packets,
  onComplete,
  children,
}: ComponentProps<MessageRenderer<CustomToolPacket, {}>>) {
  const t = useTranslations("chat.messages.timeline.skill");
  const tool = skillTool(packets);
  const { args, failed, isComplete } = readCustomToolCall(packets);
  const nameValue: unknown =
    tool?.nameArg && args ? args[tool.nameArg] : undefined;
  const name = typeof nameValue === "string" ? nameValue.trim() : "";

  useEffect(() => {
    if (isComplete) onComplete();
  }, [isComplete, onComplete]);

  const kind = tool?.kind ?? "read";
  const title = (state: "running" | "done" | "failed") => {
    if (kind === "list") return t(`list.${state}`);
    return name
      ? t(`${kind}.${state}`, { name })
      : t(`${kind}.${state}Unnamed`);
  };

  return children([
    {
      icon: kind === "list" ? STEP_ICONS.skillList : STEP_ICONS.skill,
      status: title("running"),
      // A call that never ended keeps its running title.
      doneStatus: isComplete ? title(failed ? "failed" : "done") : null,
      supportsCollapsible: true,
      timelineLayout: "timeline",
      content: null,
    },
  ]);
}

export default SkillToolRenderer;
