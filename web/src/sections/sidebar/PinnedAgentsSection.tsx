"use client";

import { useRef } from "react";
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
}

function PinnedAgentRow({
  agent,
  pinned,
  current,
  selected,
}: PinnedAgentRowProps) {
  const t = useTranslations("agents.modals");
  const mounted = useOnMount();
  const { togglePinnedAgent, canWritePins } = usePinnedAgents();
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
            if (!pinned && canWritePins) void togglePinnedAgent(agent, true);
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
                  onClick={noProp(() => togglePinnedAgent(agent, false))}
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
  const { pinnedAgents, updatePinnedAgents, isLoading } = usePinnedAgents();
  // A drop still fires a click on the link under it; this swallows that click.
  const dragged = useRef(false);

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
    updatePinnedAgents(newPins).catch(() =>
      toast.error(t("agents.card.pinFailed.message"))
    );
  }

  if (!isLoading && visibleAgents.length === 0) return null;

  return (
    <div
      data-testid="AppSidebar/pinned-agents"
      onPointerDownCapture={() => {
        dragged.current = false;
      }}
      onClickCapture={(event) => {
        if (!dragged.current) return;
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
                />
              ))
            )}
          </SortableContext>
        </SidebarLayouts.Section>
      </DndContext>
    </div>
  );
}
