"use client";

import { useContext, useEffect, useMemo, useState } from "react";
import { createPortal } from "react-dom";
import { useTranslations } from "next-intl";
import { Section, toast } from "@opal/layouts";
import { Button, ProgressBar, Text } from "@opal/components";
import {
  SvgPause,
  SvgPlay,
  SvgRefreshCw,
  SvgChevronRight,
  SvgX,
} from "@opal/icons";
import type { Message } from "@/app/app/types";
import type { DemoRecord } from "@onyx-ai/shared/api";
import { useSeeds } from "@/lib/dev/hooks";
import { StopReason, type Packet } from "@/app/app/services/streamingModels";
import { SharedChatContext } from "@/lib/chat/sharedChat";
import ChatUI, {
  type ChatUIProps,
  type ChatViewSource,
  useStoreChatViewSource,
} from "@/sections/chat/ChatUI";
import {
  useChatSessionStore,
  useCurrentIsStreamDraining,
} from "@/app/app/stores/useChatSessionStore";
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

// A saved approval is a packet, not a live tool call. Keep its decision in
// the simulated stream so replay never writes to a real approval endpoint.
export function replayPlan(packets: Packet[], records: DemoRecord[]) {
  const empty: DemoRecord[] = [];
  const normal = {
    packets,
    limit: packets.length,
    rows: empty,
    start: 0,
  };
  if (!records.length) return normal;
  const index = packets.findIndex(
    ({ obj }) =>
      obj.type === "research_agent_start" ||
      (obj.type === "tool_approval_request" && obj.approval_id === "dev-review")
  );
  const request = packets[index];
  if (!request) return normal;
  const approval = request.obj.type === "tool_approval_request";
  if (
    approval &&
    packets.some(
      ({ obj }) =>
        obj.type === "tool_approval_resolved" &&
        obj.approval_id === "dev-review"
    )
  )
    return normal;
  const rows = records.filter((row) => row.scope === "chats");
  const action = rows.find(
    (row) => row.id === (approval ? "approval" : "agent")
  );
  if (!action) return normal;
  const start = index + 1;
  const shown = rows.filter((row) => row === action || row.id === "inbox");
  const outcome =
    action.state === "Succeeded"
      ? "approved"
      : action.state === "Rejected"
        ? "rejected"
        : action.state === "Cancelled"
          ? "cancelled"
          : null;
  if (!outcome) return { ...normal, rows: shown, start, limit: start };
  if (!approval && outcome === "approved")
    return { ...normal, rows: shown, start };
  const { placement } = request;
  const playback = packets.slice(0, start);
  if (request.obj.type === "tool_approval_request")
    playback.push({
      placement,
      obj: {
        type: "tool_approval_resolved",
        approval_id: request.obj.approval_id,
        outcome,
      },
    });
  playback.push(
    { placement, obj: { type: "section_end" } },
    {
      placement: { turn_index: placement.turn_index + 1 },
      obj: {
        type: "stop",
        stop_reason:
          outcome === "cancelled"
            ? StopReason.USER_CANCELLED
            : StopReason.FINISHED,
      },
    }
  );
  return {
    ...normal,
    packets: playback,
    limit: playback.length,
    rows: shown,
    start,
  };
}

export function ReplayActions({ rows }: { rows: DemoRecord[] }) {
  const { transition } = useSeeds();
  const t = useTranslations("devMode");
  const [busy, setBusy] = useState(false);
  if (!transition) return null;
  return (
    <Section
      height="fit"
      alignItems="stretch"
      gap={2}
      padding={3}
      className="rounded-12 border border-border-01 bg-background-tint-01"
    >
      <Text as="p" font="secondary-body" color="text-03">
        {t("simulation")}
      </Text>
      {rows.map((row) => (
        <Section key={row.id} height="fit" gap={1} alignItems="stretch">
          <Text as="p" font="main-content-emphasis">
            {row.title}
          </Text>
          <Section height="fit" flexDirection="row" wrap gap={1}>
            <Text font="secondary-body" color="text-03">
              {row.state}
            </Text>
            {row.actions.map((action) => (
              <Button
                key={action}
                size="sm"
                disabled={busy}
                onClick={async () => {
                  setBusy(true);
                  try {
                    await transition({ id: row.id, action });
                  } catch {
                    toast.error(t("seedFailed"));
                  } finally {
                    setBusy(false);
                  }
                }}
              >
                {t(`actions.${action}`)}
              </Button>
            ))}
          </Section>
        </Section>
      ))}
    </Section>
  );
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
  const { workspace, transition } = useSeeds();
  const sessionId = useChatSessionStore((state) => state.currentSessionId);
  const recorded =
    sessionId && transition && workspace?.gallery.ids.includes(sessionId)
      ? workspace.records
      : undefined;
  const plan = useMemo(
    () => replayPlan(active?.packets ?? [], recorded ?? []),
    [active?.packets, recorded]
  );
  const count = Math.min(active?.count ?? 0, plan.limit);
  const stopped = count === plan.limit;

  const readOnly = example || !!active;
  useEffect(() => {
    if (!active || !slot) {
      setReplay(null);
      return;
    }
    // The last packet can leave text buffered in the typewriter. Keep
    // the frame mounted for inspection until exit or restart.
    if (stopped || active.paused) return;
    const timer = window.setTimeout(
      () =>
        setReplay({
          ...active,
          count: Math.min(count + active.speed, plan.limit),
        }),
      65
    );
    return () => window.clearTimeout(timer);
  }, [active, stopped, slot, count, plan.limit]);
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
        value={count}
        max={plan.packets.length}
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
          disabled={stopped}
          aria-label={active.paused ? t("play") : t("pause")}
          onClick={() => setReplay({ ...active, paused: !active.paused })}
        />
        <Button
          size="md"
          icon={SvgChevronRight}
          prominence="secondary"
          disabled={stopped}
          aria-label={t("step")}
          onClick={() =>
            setReplay({ ...active, paused: true, count: count + 1 })
          }
        />
        <Button
          size="md"
          prominence="tertiary"
          disabled={stopped}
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
        >{`${count}/${plan.packets.length}`}</Text>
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
              source={
                active
                  ? replaySource(source, {
                      ...active,
                      packets: plan.packets,
                      count,
                    })
                  : source
              }
            />
            {active && count >= plan.start && plan.rows.length > 0 && (
              <ReplayActions rows={plan.rows} />
            )}
          </WidgetSendContext.Provider>
        </PublishedFilesPanelContext.Provider>
      </SharedChatContext.Provider>
    </>
  );
}
