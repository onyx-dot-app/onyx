import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { TurnGroup } from "@/chat/timeline/transformers";

export interface TimelineExpansionState {
  isExpanded: boolean;
  handleToggle: () => void;
  parallelActiveTab: string;
  setParallelActiveTab: (tab: string) => void;
}

export function useTimelineExpansion(
  stopPacketSeen: boolean,
  lastTurnGroup: TurnGroup | undefined,
  hasDisplayContent: boolean = false,
): TimelineExpansionState {
  const [isExpanded, setIsExpanded] = useState(false);
  const [parallelActiveTab, setParallelActiveTab] = useState<string>("");
  const userHasToggled = useRef(false);

  const handleToggle = useCallback(() => {
    userHasToggled.current = true;
    setIsExpanded((prev) => !prev);
  }, []);

  useEffect(() => {
    if ((stopPacketSeen || hasDisplayContent) && !userHasToggled.current) {
      setIsExpanded(false);
    }
  }, [stopPacketSeen, hasDisplayContent]);

  const validTabKeys = useMemo(
    () =>
      lastTurnGroup?.isParallel && lastTurnGroup.steps.length > 0
        ? lastTurnGroup.steps.map((s) => s.key)
        : null,
    [lastTurnGroup],
  );
  if (
    validTabKeys &&
    validTabKeys[0] &&
    !validTabKeys.includes(parallelActiveTab)
  ) {
    setParallelActiveTab(validTabKeys[0]);
  }

  return {
    isExpanded,
    handleToggle,
    parallelActiveTab,
    setParallelActiveTab,
  };
}
