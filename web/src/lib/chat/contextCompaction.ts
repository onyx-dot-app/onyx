import type { BackendMessage, Message } from "@/app/app/types";
import type { MessageTreeState } from "@/app/app/services/messageTree";
import { PacketType, type Packet } from "@/app/app/services/streamingModels";

/** The server compacts an idle chat shortly before its prompt cache
 * expires, so a response that ended less than this long ago has nothing new
 * to load. Also the shortest time between two checks of one chat. */
export const COMPACTION_CHECK_DELAY_MS = 60_000;

export function hasContextCompactionPacket(packets: Packet[]): boolean {
  return packets.some(
    (packet) => packet.obj.type === PacketType.CONTEXT_COMPACTION
  );
}

/**
 * The chat saved a summary of its older messages under this response: the
 * response compacted while it ran (its packet), or the saved response says
 * so (the response compacted, or the chat compacted in the background).
 */
export function responseContextCompacted(message: Message): boolean {
  return (
    message.contextCompacted === true ||
    hasContextCompactionPacket(message.packets)
  );
}

/** The latest response of the selected branch, when the chat shows one. */
function latestResponse(history: Message[]): Message | undefined {
  const latest = history.at(-1);
  return latest && (latest.type === "assistant" || latest.type === "error")
    ? latest
    : undefined;
}

/**
 * An idle chat loads its latest page again to find a background compaction
 * of its latest saved response. `freshAt` is the last time the client got
 * the chat's saved state: a check, or the end of a load or of a response it
 * streamed. A check is due `COMPACTION_CHECK_DELAY_MS` after that time, or,
 * when the client did not see the response end, after the response started.
 */
export function needsCompactionCheck(
  history: Message[],
  now: number,
  freshAt: number | null
): boolean {
  const latest = latestResponse(history);
  if (!latest || latest.messageId == null || !latest.timeSent) return false;
  if (responseContextCompacted(latest)) return false;
  if (freshAt !== null) return now - freshAt >= COMPACTION_CHECK_DELAY_MS;
  const started = Date.parse(latest.timeSent);
  if (Number.isNaN(started)) return false;
  return now - started >= COMPACTION_CHECK_DELAY_MS;
}

/**
 * Marks the loaded responses that the saved page says compacted. The tree
 * stays the same object when no response changes, and no other field
 * changes.
 */
export function markCompactedResponses(
  tree: MessageTreeState,
  saved: BackendMessage[]
): MessageTreeState {
  const compacted = new Set(
    saved
      .filter((message) => message.context_compacted)
      .map((message) => message.message_id)
  );
  let next: MessageTreeState | null = null;
  for (const [nodeId, message] of tree) {
    if (
      message.messageId == null ||
      message.contextCompacted ||
      !compacted.has(message.messageId)
    )
      continue;
    next ??= new Map(tree);
    next.set(nodeId, { ...message, contextCompacted: true });
  }
  return next ?? tree;
}
