// Adapted from T3 Code (MIT, github.com/pingdotgg/t3code).

import { type ComponentProps, useEffect } from "react";
import { useTranslations } from "next-intl";
import {
  isFailedCustomToolDelta,
  readCustomToolCall,
  PacketType,
  type CustomToolPacket,
  type Packet,
} from "@/app/app/services/streamingModels";
import type { MessageRenderer } from "@/lib/timeline/chat/message/messageComponents/types";
import { FileBody } from "@/lib/timeline/components/bodies/FileBody";
import { STEP_ICONS } from "@/lib/timeline/icons";

interface SkillTool {
  /** `files` reads the skills that the user can edit, for the skill
   *  authoring tools; without a path it lists them. */
  kind: "read" | "load" | "list" | "files";
  /** The argument that names the skill, or for `files` the skill path. A
   *  list call names none. */
  nameArg: string | null;
}

/** The skill tools by the name the model calls them. Each tool family reads
 *  a skill by its own name. */
const SKILL_TOOLS: ReadonlyMap<string, SkillTool> = new Map([
  ["skills_read", { kind: "read", nameArg: "name" }],
  ["skill", { kind: "read", nameArg: "skill" }],
  ["load_skill", { kind: "load", nameArg: "name" }],
  ["skills_list", { kind: "list", nameArg: null }],
  ["skill_files", { kind: "files", nameArg: "path" }],
]);

function skillTool(packets: readonly Packet[]): SkillTool | undefined {
  for (const { obj } of packets) {
    if (obj.type === PacketType.CUSTOM_TOOL_START)
      return SKILL_TOOLS.get(obj.tool_name);
  }
  return undefined;
}

/** The skill or path that a call names; empty when it names none. */
function namedArgument(
  tool: SkillTool | undefined,
  args: Record<string, unknown> | null | undefined
): string {
  const value: unknown = tool?.nameArg && args ? args[tool.nameArg] : undefined;
  return typeof value === "string" ? value.trim() : "";
}

/** A call that lists the skills uses none of them. */
export function isSkillListCall(packets: readonly Packet[]): boolean {
  const tool = skillTool(packets);
  if (tool?.kind === "files") {
    return namedArgument(tool, readCustomToolCall(packets).args) === "";
  }
  return tool?.kind === "list";
}

/** The text that the call returned: a skill list or file list, or the text
 *  of a file. A failed call returns none, since its reason can be private. */
function resultText(packets: readonly Packet[]): string | null {
  let text: string | null = null;
  for (const { obj } of packets) {
    if (obj.type !== PacketType.CUSTOM_TOOL_DELTA) continue;
    if (isFailedCustomToolDelta(obj)) return null;
    if (typeof obj.data === "string") text = obj.data;
  }
  return text;
}

/** The file that a call read, as `<skill>/<path>`; null for a call that
 *  lists skills or files. A read or load names a skill and reads its
 *  SKILL.md; a `files` call reads a file when its path goes past the skill
 *  folder. */
function readFilePath(kind: SkillTool["kind"], name: string): string | null {
  if (!name) return null;
  if (kind === "read" || kind === "load") return `${name}/SKILL.md`;
  if (kind !== "files") return null;
  const parts = name.split("/").filter((part) => part && part !== ".");
  return parts.length > 1 ? parts.join("/") : null;
}

export function isSkillToolPacket(packet: Packet): boolean {
  return skillTool([packet]) !== undefined;
}

/** A skill read, load or list, or a read of the skills the user can edit,
 *  as its own step. A read or load title names the skill, as T3 Code titles
 *  a Claude skill call. The step opens to what the call returned. */
export function SkillToolRenderer({
  packets,
  onComplete,
  children,
}: ComponentProps<MessageRenderer<CustomToolPacket, {}>>) {
  const t = useTranslations("chat.messages.timeline.skill");
  const tRead = useTranslations("chat.toolCards.read");
  const tool = skillTool(packets);
  const { args, failed, isComplete } = readCustomToolCall(packets);
  const name = namedArgument(tool, args);
  const text = failed ? null : resultText(packets);

  useEffect(() => {
    if (isComplete) onComplete();
  }, [isComplete, onComplete]);

  const kind = tool?.kind ?? "read";
  const filePath = readFilePath(kind, name);
  const title = (state: "running" | "done" | "failed") => {
    if (kind === "list") return t(`list.${state}`);
    return name
      ? t(`${kind}.${state}`, { name })
      : t(`${kind}.${state}Unnamed`);
  };

  return children([
    {
      icon:
        kind === "list" || (kind === "files" && !name)
          ? STEP_ICONS.skillList
          : STEP_ICONS.skill,
      status: title("running"),
      // A call that never ended keeps its running title.
      doneStatus: isComplete ? title(failed ? "failed" : "done") : null,
      supportsCollapsible: true,
      timelineLayout: "timeline",
      // A list shows whole, without line numbers; a file shows its first
      // lines under its path.
      content:
        text === null ? null : (
          <FileBody
            content={text}
            path={filePath ?? ""}
            emptyLabel={tRead("emptyFile.label")}
            moreLinesLabel={(count) => tRead("moreLines.label", { count })}
            showAllLabel={tRead("showAll.button")}
            excerpt={filePath === null}
          />
        ),
    },
  ]);
}

export default SkillToolRenderer;
