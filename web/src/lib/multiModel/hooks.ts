"use client";

import { useMemo } from "react";
import { useCurrentMessageTree } from "@/app/app/stores/useChatSessionStore";
import { messageModelName } from "@/lib/timeline/chat/message/multiModel";

export function useDistinctModelsUsed(): number {
  const messageTree = useCurrentMessageTree();
  return useMemo(() => {
    if (!messageTree) return 0;
    const names = new Set<string>();
    messageTree.forEach((m) => {
      const name = messageModelName(m);
      if (name) names.add(name);
    });
    return names.size;
  }, [messageTree]);
}
