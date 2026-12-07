import { useEffect, useMemo } from "react";
import { useShallow } from "zustand/react/shallow";

import { Packet } from "@/chat/streamingModels";
import type { ToolCardSpec } from "@/chat/toolCards";

export function useToolCards<Entry, Local, Card>(
  packets: Packet[],
  spec: ToolCardSpec<Entry, Local, Card>,
): Card[] {
  const packetCount = packets.length;
  const entries = useMemo(
    () => spec.read(packets.slice(0, packetCount)),
    [packets, packetCount, spec],
  );
  const localStatuses = spec.useLocalStatuses(
    useShallow((state) =>
      entries.map((entry) => state.localStatuses.get(spec.id(entry))),
    ),
  );
  const resolvedIds = entries.filter(spec.resolved).map(spec.id).join(" ");
  useEffect(() => {
    if (resolvedIds) spec.forgetStatuses(resolvedIds.split(" "));
  }, [resolvedIds, spec]);
  return useMemo(
    () => entries.map((entry, index) => spec.card(entry, localStatuses[index])),
    [entries, localStatuses, spec],
  );
}
