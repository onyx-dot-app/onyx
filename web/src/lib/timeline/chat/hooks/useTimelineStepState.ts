import { useMemo } from "react";
import { TurnGroup } from "@/lib/timeline/chat/transformers";
import { isMemoryToolPackets } from "@/lib/timeline/chat/packetHelpers";
import {
  constructCurrentMemoryState,
  isMemoryWrite,
  MemoryChange,
} from "@/lib/timeline/chat/renderers/memory/memoryStateUtils";

/** The memory changes that a response saved, in order. */
export function useTimelineStepState(turnGroups: TurnGroup[]): MemoryChange[] {
  return useMemo(
    () =>
      turnGroups.flatMap((tg) =>
        tg.steps.flatMap((step) => {
          if (!isMemoryToolPackets(step.packets)) return [];
          const { change } = constructCurrentMemoryState(step.packets);
          return change && isMemoryWrite(change) ? [change] : [];
        })
      ),
    [turnGroups]
  );
}
