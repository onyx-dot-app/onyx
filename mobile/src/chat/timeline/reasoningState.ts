import { Packet, PacketType, ReasoningDelta } from "@/chat/streamingModels";

const MAX_TITLE_LENGTH = 60;

export interface ReasoningState {
  hasStart: boolean;
  hasEnd: boolean;
  content: string;
}

export interface FirstParagraph {
  title: string | null;
  remainingContent: string;
}

export function extractFirstParagraph(content: string): FirstParagraph {
  if (!content || content.trim().length === 0) {
    return { title: null, remainingContent: content };
  }

  const trimmed = content.trim();
  const firstLine = trimmed.split(/\n\n|\n/)[0]?.trim();
  if (!firstLine) {
    return { title: null, remainingContent: content };
  }

  if (!/^#+\s/.test(firstLine)) {
    return { title: null, remainingContent: content };
  }

  const cleanTitle = firstLine.replace(/^#+\s*/, "").trim();
  if (cleanTitle.length > MAX_TITLE_LENGTH) {
    return { title: null, remainingContent: content };
  }

  return {
    title: cleanTitle,
    remainingContent: trimmed.slice(firstLine.length).replace(/^\n+/, ""),
  };
}

export function resolveGroupReasoning(
  groupedPacketsMap: Map<string, Packet[]>,
  groupKey: string | null,
): string | null {
  if (groupKey === null) {
    return null;
  }
  const group = groupedPacketsMap.get(groupKey);
  return group ? constructCurrentReasoningState(group).content : null;
}

export function constructCurrentReasoningState(
  packets: Packet[],
): ReasoningState {
  const hasStart = packets.some(
    (packet) => packet.obj.type === PacketType.REASONING_START,
  );
  const hasEnd = packets.some(
    (packet) =>
      packet.obj.type === PacketType.SECTION_END ||
      packet.obj.type === PacketType.ERROR ||
      packet.obj.type === PacketType.REASONING_DONE,
  );
  const content = packets
    .filter((packet) => packet.obj.type === PacketType.REASONING_DELTA)
    .map((packet) => (packet.obj as ReasoningDelta).reasoning)
    .join("");

  return { hasStart, hasEnd, content };
}
