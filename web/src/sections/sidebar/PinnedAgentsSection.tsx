"use client";

import { useRef, useState } from "react";
import { useTranslations } from "next-intl";
import {
  DndContext,
  closestCenter,
  type DragEndEvent,
  type SensorDescriptor,
  type SensorOptions,
} from "@dnd-kit/core";
import {
  arrayMove,
  SortableContext,
  useSortable,
  verticalListSortingStrategy,
} from "@dnd-kit/sortable";
import { CSS } from "@dnd-kit/utilities";
import { Button, SidebarTab } from "@opal/components";
import { Hoverable } from "@opal/core";
import { SvgX } from "@opal/icons";
import { SidebarLayouts, toast } from "@opal/layouts";
import { SidebarLoader } from "@opal/loaders";
import useOnMount from "@/hooks/useOnMount";
import { useActiveAgent, usePinnedAgents } from "@/lib/agents/hooks";
import type { MinimalAgent } from "@/lib/agents/types";
import { isFixtureId } from "@/lib/dev/fixtureIds";
import { useAppPosition } from "@/lib/navigation/hooks";
import { noProp } from "@/lib/utils";
import AgentAvatar from "@/refresh-components/avatars/AgentAvatar";

interface PinnedAgentRowProps {
  agent: MinimalAgent;
  pinned: boolean;
  current: boolean;
  selected: boolean;
  canWritePins: boolean;
  togglePin: (agent: MinimalAgent, pin: boolean) => void;
}

function PinnedAgentRow({
  agent,
  pinned,
  current,
  selected,
  canWritePins,
  togglePin,
}: PinnedAgentRowProps) {
  const t = useTranslations("agents.modals");
  const mounted = useOnMount();
  const link = useAppPosition().linkToAgent(agent.id);
  const { attributes, listeners, setNodeRef, transform, isDragging } =
    useSortable({ id: agent.id, disabled: isFixtureId(agent.id) });

  const sortable = mounted && {
    ref: setNodeRef,
    style: {
      transform: CSS.Transform.toString(transform),
      ...(isDragging && { zIndex: 1000, position: "relative" as const }),
    },
    ...attributes,
    ...listeners,
  };

  return (
    <div data-testid="PinnedAgentRow" {...sortable}>
      <Hoverable.Root group="PinnedAgentRow/unpin">
        <SidebarTab
          icon={() => <AgentAvatar agent={agent} />}
          href={link.href}
          onClick={(event) => {
            link.onClick(event);
            if (!pinned && canWritePins) togglePin(agent, true);
          }}
          selected={selected}
          rightChildren={
            // Opening the current agent pins it again, so it has no unpin.
            !current && (
              <Hoverable.Item group="PinnedAgentRow/unpin">
                <Button
                  icon={SvgX}
                  prominence="internal"
                  size="sm"
                  disabled={!canWritePins || isFixtureId(agent.id)}
                  onClick={noProp(() => togglePin(agent, false))}
                  tooltip={t("agentButton.unpin.tooltip")}
                />
              </Hoverable.Item>
            )
          }
        >
          {agent.name}
        </SidebarTab>
      </Hoverable.Root>
    </div>
  );
}

interface PinnedAgentsSectionProps {
  sensors: SensorDescriptor<SensorOptions>[];
}

/** The pinned agents, then the current agent when it is not pinned. The
 * Assistant (id 0) never shows. */
export default function PinnedAgentsSection({
  sensors,
}: PinnedAgentsSectionProps) {
  const t = useTranslations();
  const activeAgent = useActiveAgent();
  const appPosition = useAppPosition();
  const {
    pinnedAgents: savedPins,
    updatePinnedAgents,
    canWritePins,
    isLoading,
  } = usePinnedAgents();
  // A pointer drop fires one click on the link under it; this swallows it.
  const dragged = useRef(false);
  // Each write sends the whole list, so the writes go one at a time, in the
  // order they were made: an earlier one that arrived late would put its older
  // list back. Until the last one settles, the list shows the newest write.
  const [queuedPins, setQueuedPins] = useState<MinimalAgent[] | null>(null);
  const latestPins = useRef<MinimalAgent[] | null>(null);
  const pinSaves = useRef<Promise<void>>(Promise.resolve());
  const lastPinSave = useRef(0);
  const pinnedAgents = queuedPins ?? savedPins;

  function savePins(list: MinimalAgent[]) {
    latestPins.current = list;
    setQueuedPins(list);
    const saveId = ++lastPinSave.current;
    pinSaves.current = pinSaves.current.then(async () => {
      try {
        await updatePinnedAgents(list);
      } catch {
        toast.error(t("agents.card.pinFailed.message"));
      } finally {
        if (saveId === lastPinSave.current) {
          latestPins.current = null;
          setQueuedPins(null);
        }
      }
    });
  }

  function togglePin(agent: MinimalAgent, pin: boolean) {
    // Opening a chat pins quietly, so a refused pin is skipped quietly.
    if (!canWritePins || isFixtureId(agent.id)) return;
    const current = latestPins.current ?? savedPins;
    savePins(
      pin ? [...current, agent] : current.filter((a) => a.id !== agent.id)
    );
  }

  const isPinned = (id: number) => pinnedAgents.some((a) => a.id === id);
  const unpinnedCurrent =
    activeAgent && !isPinned(activeAgent.id) ? activeAgent : undefined;
  const visibleAgents = [
    ...pinnedAgents,
    ...(unpinnedCurrent ? [unpinnedCurrent] : []),
  ].filter((agent) => agent.id !== 0);
  const ids = visibleAgents.map((agent) => agent.id);

  const urlAgentId = appPosition.agent();
  const highlightable =
    appPosition.isAgent() ||
    appPosition.isNewSession() ||
    appPosition.isChat() ||
    appPosition.isSharedChat();

  function handleDragEnd({ active, over }: DragEndEvent) {
    const from = ids.indexOf(Number(active.id));
    const to = over ? ids.indexOf(Number(over.id)) : -1;
    if (from === -1 || to === -1 || from === to) return;
    // Dragging the unpinned current agent pins it; other drags only reorder.
    const newPins = arrayMove(visibleAgents, from, to).filter(
      (agent) => agent !== unpinnedCurrent || agent.id === active.id
    );
    savePins(newPins);
  }

  if (!isLoading && visibleAgents.length === 0) return null;

  return (
    <div
      data-testid="AppSidebar/pinned-agents"
      onPointerDownCapture={() => {
        dragged.current = false;
      }}
      onClickCapture={(event) => {
        // A keyboard click (detail 0) never comes from a drop.
        if (!dragged.current || event.detail === 0) return;
        dragged.current = false;
        event.preventDefault();
        event.stopPropagation();
      }}
    >
      <DndContext
        sensors={sensors}
        collisionDetection={closestCenter}
        onDragStart={() => {
          dragged.current = true;
        }}
        onDragEnd={handleDragEnd}
        onDragCancel={() => {
          dragged.current = false;
        }}
      >
        <SidebarLayouts.Section
          title={t("sidebar.appSidebar.pinnedAgents.title")}
        >
          <SortableContext items={ids} strategy={verticalListSortingStrategy}>
            {isLoading ? (
              <SidebarLoader count={3} />
            ) : (
              visibleAgents.map((agent) => (
                <PinnedAgentRow
                  key={agent.id}
                  agent={agent}
                  pinned={agent !== unpinnedCurrent}
                  current={agent.id === activeAgent?.id}
                  selected={
                    highlightable &&
                    (urlAgentId ?? activeAgent?.id) === agent.id
                  }
                  canWritePins={canWritePins}
                  togglePin={togglePin}
                />
              ))
            )}
          </SortableContext>
        </SidebarLayouts.Section>
      </DndContext>
    </div>
  );
}
