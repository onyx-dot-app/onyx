"use client";

import { useContext, useEffect, useMemo, useState } from "react";
import type { PublishFilesToolPacket } from "@/app/app/services/streamingModels";
import {
  readPublishCall,
  useDocumentDraftInPanel,
} from "@/lib/chat/documentDrafts";
import { PublishedFilesPanelContext } from "@/lib/chat/filesPanel";
import { useSandboxCallStatus } from "@/lib/sandbox/hooks";
import type { GroupedPacket } from "@/lib/timeline/chat/hooks/packetProcessor";
import { isPublishFilesToolPacket } from "@/lib/timeline/chat/message/messageComponents/renderMessageComponent";

interface PublishCallPackets {
  key: string;
  packets: PublishFilesToolPacket[];
}

/** The message's publish and document-write calls, nested calls included. */
function publishCalls(groups: GroupedPacket[]): PublishCallPackets[] {
  const calls: PublishCallPackets[] = [];
  for (const group of groups) {
    const key = `${group.turn_index}-${group.tab_index}`;
    if (group.packets.some(isPublishFilesToolPacket))
      calls.push({
        key,
        packets: group.packets as PublishFilesToolPacket[],
      });
    for (const nested of group.nestedCalls) {
      if (nested.packets.some(isPublishFilesToolPacket))
        calls.push({
          key: `${key}-${nested.subTurnIndex}`,
          packets: nested.packets as PublishFilesToolPacket[],
        });
    }
  }
  return calls;
}

const NO_OP = () => {};

function PublishCallInPanel({
  callKey,
  packets,
  ended,
  saved,
}: {
  callKey: string;
  packets: PublishFilesToolPacket[];
  ended: boolean;
  saved: boolean;
}) {
  const panel = useContext(PublishedFilesPanelContext);
  const call = useMemo(() => readPublishCall(packets), [packets]);
  const { isComplete } = useSandboxCallStatus(packets, call.end, ended, NO_OP);
  useDocumentDraftInPanel(panel, callKey, call, isComplete, saved);
  return null;
}

/**
 * Brings the files of a message's turn to the chat's panel
 * (useDocumentDraftInPanel). It follows the message's packets, not the
 * timeline's cards, so a folded run still shows its files. `saved`: the turn
 * is not live.
 */
export function TurnFilesInPanel({
  groups,
  saved,
}: {
  groups: GroupedPacket[];
  saved: boolean;
}) {
  const calls = useMemo(() => publishCalls(groups), [groups]);
  // Follows `saved` a render later, so the last file of a live turn still
  // comes to the panel when its call and the turn end in one render.
  const [settled, setSettled] = useState(saved);
  useEffect(() => setSettled(saved), [saved]);
  return calls.map((call) => (
    <PublishCallInPanel
      key={call.key}
      callKey={call.key}
      packets={call.packets}
      ended={saved}
      saved={settled}
    />
  ));
}
