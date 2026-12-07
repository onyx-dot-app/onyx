import { useEffect, useMemo, useRef, useState } from "react";

import {
  MessageDelta,
  MessageStart,
  Packet,
  PacketType,
} from "@/chat/streamingModels";
import { openUrl } from "@/chat/openSource";
import { StreamingMarkdown } from "@/components/chat/StreamingMarkdown";
import { useTypewriter } from "@/hooks/useTypewriter";

import type { FullChatState, MessageRenderer } from "./timelineContract";

function accumulateContent(packets: Packet[]): string {
  let content = "";
  for (const packet of packets) {
    if (
      packet.obj.type === PacketType.MESSAGE_START ||
      packet.obj.type === PacketType.MESSAGE_DELTA
    ) {
      content += (packet.obj as MessageStart | MessageDelta).content ?? "";
    }
  }
  return content;
}

export const MessageTextRenderer: MessageRenderer<Packet, FullChatState> = ({
  packets,
  onComplete,
  animate,
  stopPacketSeen,
  children,
}) => {
  const content = useMemo(() => accumulateContent(packets), [packets]);

  // Reproduces the processor's `isComplete` (MESSAGE_END or STOP) from the contract props — the signal
  // that tells the typewriter to drain to the end and snap.
  const messageEndSeen = useMemo(
    () => packets.some((packet) => packet.obj.type === PacketType.MESSAGE_END),
    [packets],
  );
  const isStreamFinished = stopPacketSeen || messageEndSeen;

  const [animateAtMount] = useState(() => animate);
  const { displayed } = useTypewriter(
    content,
    animateAtMount,
    isStreamFinished,
  );

  const streamFullyDisplayed =
    isStreamFinished && displayed.length >= content.length;
  const onCompleteFiredRef = useRef(false);
  useEffect(() => {
    if (streamFullyDisplayed && !onCompleteFiredRef.current) {
      onCompleteFiredRef.current = true;
      onComplete();
    }
  }, [streamFullyDisplayed, onComplete]);

  return children([
    {
      icon: null,
      status: null,
      content: (
        <StreamingMarkdown
          content={displayed}
          isStreaming={!isStreamFinished}
          onLinkPress={openUrl}
        />
      ),
    },
  ]);
};
