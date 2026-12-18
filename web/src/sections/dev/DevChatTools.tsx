"use client";

import { useContext, useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { useTranslations } from "next-intl";
import { Section } from "@opal/layouts";
import { Button, ProgressBar, Text } from "@opal/components";
import {
  SvgPause,
  SvgPlay,
  SvgRefreshCw,
  SvgChevronRight,
  SvgX,
} from "@opal/icons";
import type { Message } from "@/app/app/types";
import type { Packet } from "@/app/app/services/streamingModels";
import { SharedChatContext } from "@/lib/chat/sharedChat";
import ChatUI, {
  type ChatUIProps,
  type ChatViewSource,
  useStoreChatViewSource,
} from "@/sections/chat/ChatUI";
import { useCurrentIsStreamDraining } from "@/app/app/stores/useChatSessionStore";
import { PublishedFilesPanelContext } from "@/sections/chat/PublishedFileCards";
import { WidgetSendContext } from "@/sections/chat/WidgetCard";
import { useVoiceMode } from "@/providers/VoiceModeProvider";
import { ChatToolsSlot } from "./DevMode";

// session_loading.py restores the entire answer as one delta. Keep real
// stream boundaries when available, and subdivide only a saved answer.
export function replayPackets(
  packets: Packet[],
  restoredPacketCount = 0
): Packet[] {
  if (restoredPacketCount !== packets.length) return packets.slice();
  if (packets.filter((p) => p.obj.type === "message_delta").length !== 1)
    return packets.slice();
  return packets.flatMap((packet): Packet[] => {
    if (packet.obj.type !== "message_delta" || !packet.obj.content)
      return [packet];
    const obj = packet.obj;
    const chunks = obj.content.match(/[\s\S]{1,12}/gu) ?? [];
    return chunks.map((content) => ({ ...packet, obj: { ...obj, content } }));
  });
}

interface Replay {
  answer: Message;
  packets: Packet[];
  count: number;
  paused: boolean;
  speed: number;
  run: number;
}

// Replace only the answer in the displayed branch. Multi-model panels
// read the tree, while single answers read the ordered message list.
export function replaySource(
  source: ChatViewSource,
  replay: Replay
): ChatViewSource {
  const { answer, packets, count, run } = replay;
  const frame: Message = {
    ...answer,
    packets: packets.slice(0, count),
    packetCount: count,
    restoredPacketCount: 0,
    is_generating: count < packets.length,
  };
  const messageTree = new Map(source.messageTree);
  messageTree.set(answer.nodeId, frame);
  return {
    ...source,
    chatState: "streaming",
    messages: source.messages.map((m) => (m === answer ? frame : m)),
    messageTree,
    replay: { nodeId: answer.nodeId, run },
  };
}

export function DevChatTools({
  example,
  previewDocument,
  scrollToTurn,
  ...props
}: ChatUIProps & {
  example: boolean;
  previewDocument: ChatUIProps["setPresentingDocument"];
  scrollToTurn: () => void;
}) {
  const t = useTranslations("devMode");
  const slot = useContext(ChatToolsSlot);
  const files = useContext(PublishedFilesPanelContext);
  const send = useContext(WidgetSendContext);
  const source = useStoreChatViewSource();
  const {
    isManualTTSLoading,
    isManualTTSPlaying,
    isTTSLoading,
    isTTSPlaying,
    isAwaitingAutoPlaybackStart,
  } = useVoiceMode();
  const draining = useCurrentIsStreamDraining();
  const last = source.messages.findLast(
    (m) => m.type === "assistant" || m.type === "error"
  );
  const [replay, setReplay] = useState<Replay | null>(null);
  // Stopping playback can leave the last node ID set. Only active or
  // pending speech needs its renderer to stay mounted.
  const idle =
    source.chatState === "input" &&
    !draining &&
    !isManualTTSLoading &&
    !isManualTTSPlaying &&
    !isTTSLoading &&
    !isTTSPlaying &&
    !isAwaitingAutoPlaybackStart;
  const active = replay && replay.answer === last && idle ? replay : null;
  const done = active !== null && active.count === active.packets.length;
  const readOnly = example || !!active;
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- timer that advances the packet replay
  useEffect(() => {
    if (!active || !slot) {
      setReplay(null);
      return;
    }
    // The last packet can leave text buffered in the typewriter. Keep
    // the frame mounted for inspection until exit or restart.
    if (done || active.paused) return;
    const timer = window.setTimeout(
      () =>
        setReplay({
          ...active,
          count: Math.min(active.count + active.speed, active.packets.length),
        }),
      65
    );
    return () => window.clearTimeout(timer);
  }, [active, done, slot]);
  function start() {
    if (!last?.packets.length) return;
    setReplay({
      answer: last,
      packets: replayPackets(last.packets, last.restoredPacketCount),
      count: 0,
      paused: false,
      speed: active?.speed ?? 1,
      run: (active?.run ?? 0) + 1,
    });
    scrollToTurn();
  }
  const controls = active ? (
    <Section height="fit" alignItems="stretch" gap={2}>
      <ProgressBar
        value={active.count}
        max={active.packets.length}
        aria-label={t("replay")}
      />
      <Section height="fit" flexDirection="row" gap={1} wrap>
        <Button
          size="md"
          icon={SvgRefreshCw}
          prominence="secondary"
          aria-label={t("restart")}
          onClick={start}
        />
        <Button
          size="md"
          icon={active.paused ? SvgPlay : SvgPause}
          disabled={done}
          aria-label={active.paused ? t("play") : t("pause")}
          onClick={() => setReplay({ ...active, paused: !active.paused })}
        />
        <Button
          size="md"
          icon={SvgChevronRight}
          prominence="secondary"
          disabled={done}
          aria-label={t("step")}
          onClick={() =>
            setReplay({ ...active, paused: true, count: active.count + 1 })
          }
        />
        <Button
          size="md"
          prominence="tertiary"
          disabled={done}
          onClick={() =>
            setReplay({
              ...active,
              speed: active.speed === 4 ? 1 : active.speed * 2,
            })
          }
        >{`${active.speed}×`}</Button>
        <Text
          font="secondary-body"
          color="text-03"
        >{`${active.count}/${active.packets.length}`}</Text>
        <Button
          size="md"
          icon={SvgX}
          prominence="tertiary"
          aria-label={t("stop")}
          tooltip={t("stop")}
          onClick={() => setReplay(null)}
        />
      </Section>
    </Section>
  ) : (
    <Button
      width="full"
      size="md"
      variant="action"
      icon={SvgPlay}
      disabled={!last?.packets.length || !idle}
      onClick={start}
    >
      {t("latest")}
    </Button>
  );
  return (
    <>
      {slot && createPortal(controls, slot)}
      <SharedChatContext.Provider value={readOnly}>
        <PublishedFilesPanelContext.Provider value={readOnly ? null : files}>
          <WidgetSendContext.Provider value={readOnly ? null : send}>
            <ChatUI
              {...props}
              {...(readOnly
                ? {
                    setPresentingDocument: previewDocument,
                    onSubmit: undefined,
                    onResubmit: undefined,
                    onEditMessage: undefined,
                    stopGenerating: undefined,
                    onMessageSelection: undefined,
                  }
                : {})}
              source={active ? replaySource(source, active) : props.source}
            />
          </WidgetSendContext.Provider>
        </PublishedFilesPanelContext.Provider>
      </SharedChatContext.Provider>
    </>
  );
}
