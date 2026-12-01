import type { Packet } from "@/app/app/services/streamingModels";

/** An unindexed stop ends every answer; other unindexed packets belong to the first. */
export function packetRecipient(
  packet: Packet,
  answerCount: number
): number | "all" | null {
  if (answerCount === 1) return 0;
  const index = packet.placement?.model_index;
  if (index == null) return packet.obj.type === "stop" ? "all" : 0;
  return Number.isInteger(index) && index >= 0 && index < answerCount
    ? index
    : null;
}
