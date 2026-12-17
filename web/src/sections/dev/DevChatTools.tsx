"use client";

import { useContext, useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { useTranslations } from "next-intl";
import { Section } from "@opal/layouts";
import { Button, Modal, ProgressBar, Text } from "@opal/components";
import { SvgPause, SvgPlay, SvgRefreshCw, SvgChevronRight } from "@opal/icons";
import type { MinimalAgent } from "@/lib/agents/types";
import type { Message } from "@/app/app/types";
import type { Packet } from "@/app/app/services/streamingModels";
import { SharedChatContext } from "@/lib/chat/sharedChat";
import AgentMessage from "@/lib/timeline/chat/message/messageComponents/AgentMessage";
import { ChatToolsSlot } from "./DevMode";
import { SampleProjects, useSampleProjects } from "./SampleProjects";

const placement = { turn_index: 0 };
const sample = `## Launch readiness

Two tasks remain before **Friday's release**.

| Task | Owner | Status |
| --- | --- | --- |
| Browser checks | Design | Complete |
| Update examples | Docs | In review |
| Publish build | Engineering | Pending |

Run the final checks locally:

\`\`\`sh
bun run types:check
\`\`\`

Once both tasks are complete, share the release notes with the team.`;
function samplePackets(content: string): Packet[] {
  const packets: Packet[] = [
    {
      placement,
      obj: {
        type: "message_start",
        id: "sample",
        content: "",
        final_documents: null,
      },
    },
    {
      placement,
      obj: {
        type: "message_delta",
        content,
      },
    },
    { placement, obj: { type: "message_end" } },
    { placement, obj: { type: "stop" } },
  ];

  return replayPackets(packets, packets.length);
}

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

interface PlaybackProps {
  agent: MinimalAgent;
  packets: Packet[];
  onClose: () => void;
}

function Playback({ agent, packets, onClose }: PlaybackProps) {
  const t = useTranslations("devMode");
  const [count, setCount] = useState(0);
  const [paused, setPaused] = useState(false);
  const [speed, setSpeed] = useState(1);
  const [run, setRun] = useState(0);
  const done = count === packets.length;
  useEffect(() => {
    if (paused || done) return;
    const timer = window.setInterval(
      () => setCount((n) => Math.min(n + speed, packets.length)),
      65
    );
    return () => window.clearInterval(timer);
  }, [paused, done, speed, packets.length]);

  return (
    <Modal
      open
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
    >
      <Modal.Content width="lg" height="fit">
        <Modal.Header title={t("replay")} onClose={onClose} />
        <Modal.Body>
          <div className="h-[45dvh] w-full overflow-auto">
            <SharedChatContext.Provider value={true}>
              <AgentMessage
                key={run}
                rawPackets={packets.slice(0, count)}
                packetCount={count}
                nodeId={-1}
                llmManager={null}
                chatState={{ agent, isReplay: true }}
                hideFooter
                disableTTS
              />
            </SharedChatContext.Provider>
          </div>
        </Modal.Body>
        <Modal.Footer>
          <Section height="fit" alignItems="stretch" gap={2}>
            <ProgressBar
              value={count}
              max={packets.length}
              aria-label={t("replay")}
            />
            <Section height="fit" flexDirection="row" wrap gap={1}>
              <Button
                icon={SvgRefreshCw}
                prominence="secondary"
                aria-label={t("restart")}
                onClick={() => {
                  setRun(run + 1);
                  setCount(0);
                  setPaused(false);
                }}
              />
              <Button
                icon={paused ? SvgPlay : SvgPause}
                disabled={done}
                aria-label={paused ? t("play") : t("pause")}
                onClick={() => setPaused(!paused)}
              />
              <Button
                icon={SvgChevronRight}
                prominence="secondary"
                disabled={done}
                aria-label={t("step")}
                onClick={() => {
                  setPaused(true);
                  setCount(count + 1);
                }}
              />
              <Button
                prominence="tertiary"
                onClick={() => setSpeed(speed === 4 ? 1 : speed * 2)}
              >{`${speed}×`}</Button>
              <div className="ms-auto">
                <Text
                  font="secondary-body"
                  color="text-03"
                >{`${packets[count - 1]?.obj.type ?? ""} · ${count}/${packets.length}`}</Text>
              </div>
            </Section>
          </Section>
        </Modal.Footer>
      </Modal.Content>
    </Modal>
  );
}

interface DevChatToolsProps {
  agent: MinimalAgent;
  messages: Message[];
  idle: boolean;
}

export function DevChatTools({ agent, messages, idle }: DevChatToolsProps) {
  const slot = useContext(ChatToolsSlot);
  const { selected, select } = useSampleProjects();
  if (selected)
    return (
      <Playback
        agent={agent}
        packets={samplePackets(selected)}
        onClose={() => select("")}
      />
    );
  return slot
    ? createPortal(
        <ChatTools agent={agent} messages={messages} idle={idle} />,
        slot
      )
    : null;
}

function ChatTools({ agent, messages, idle }: DevChatToolsProps) {
  const t = useTranslations("devMode");
  const [packets, setPackets] = useState<Packet[]>();
  const last = messages.findLast(
    (m) => m.type === "assistant" && m.packets.length > 0
  );
  return (
    <Section height="fit" alignItems="stretch" gap={3}>
      <Section
        height="fit"
        flexDirection="row"
        wrap
        justifyContent="between"
        gap={2}
      >
        <Button
          size="md"
          variant="action"
          disabled={!idle || !last}
          icon={SvgPlay}
          onClick={() =>
            last &&
            setPackets(replayPackets(last.packets, last.restoredPacketCount))
          }
        >
          {t("latest")}
        </Button>
        <Button
          size="md"
          prominence="secondary"
          onClick={() => setPackets(samplePackets(sample))}
        >
          {t("sample")}
        </Button>
      </Section>
      <SampleProjects />
      {packets && (
        <Playback
          agent={agent}
          packets={packets}
          onClose={() => setPackets(undefined)}
        />
      )}
    </Section>
  );
}
