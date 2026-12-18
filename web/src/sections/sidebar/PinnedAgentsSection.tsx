"use client";

import { useCallback, useEffect, useMemo, useRef } from "react";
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
import { useActiveAgent, useAgents, usePinnedAgents } from "@/lib/agents/hooks";
import type { MinimalAgent } from "@/lib/agents/types";
import { isFixtureId } from "@/lib/dev/fixtureIds";
import { useAppPosition } from "@/lib/navigation/hooks";
import { noProp } from "@/lib/utils";
import AgentAvatar from "@/refresh-components/avatars/AgentAvatar";

/** The pinned agents, then the current agent when it is not pinned. The
 * Assistant (id 0) never shows. */
export function buildVisibleAgents(
  pinnedAgents: MinimalAgent[],
  activeAgent: MinimalAgent | undefined
): [MinimalAgent[], boolean] {
  if (!activeAgent)
    return [pinnedAgents.filter((agent) => agent.id !== 0), false];
  const currentAgentIsPinned = pinnedAgents.some(
    (pinnedAgent) => pinnedAgent.id === activeAgent.id
  );
  const visibleAgents = (
    currentAgentIsPinned ? pinnedAgents : [...pinnedAgents, activeAgent]
  ).filter((agent) => agent.id !== 0);

  return [visibleAgents, currentAgentIsPinned];
}

interface SortableItemProps {
  id: number;
  children?: React.ReactNode;
}

function SortableItem({ id, children }: SortableItemProps) {
  const isMounted = useOnMount();
  const { attributes, listeners, setNodeRef, transform, isDragging } =
    useSortable({ id, disabled: isFixtureId(id) });

  // Releasing a drag still fires a click, and the tab underneath is a link, so
  // the drop navigated. Remember that a drag happened and swallow that one
  // click; the flag clears on the next press, which leaves plain clicks alone.
  const dragged = useRef(false);
  useEffect(() => {
    if (isDragging) dragged.current = true;
  }, [isDragging]);

  if (!isMounted) {
    return <div data-testid="PinnedAgentRow">{children}</div>;
  }

  return (
    <div
      ref={setNodeRef}
      style={{
        transform: CSS.Transform.toString(transform),
        ...(isDragging && { zIndex: 1000, position: "relative" as const }),
      }}
      {...attributes}
      {...listeners}
      // Capture phase: these run before the listeners spread above, so dnd-kit
      // still sees the press, and the click never reaches the link.
      onPointerDownCapture={() => {
        dragged.current = false;
      }}
      onClickCapture={(event) => {
        if (!dragged.current) return;
        event.preventDefault();
        event.stopPropagation();
      }}
      data-testid="PinnedAgentRow"
    >
      {children}
    </div>
  );
}

interface PinnedAgentButtonProps {
  agent: MinimalAgent;
}

function PinnedAgentButton({ agent }: PinnedAgentButtonProps) {
  const t = useTranslations("agents.modals");
  const activeAgent = useActiveAgent();
  const { pinnedAgents, togglePinnedAgent, canWritePins } = usePinnedAgents();
  const isActuallyPinned = pinnedAgents.some((a) => a.id === agent.id);
  const isCurrentAgent = activeAgent?.id === agent.id;
  const appPosition = useAppPosition();
  // The agent the URL names, else the open chat's.
  const urlAgentId = appPosition.agent();
  const isOpenAgent =
    urlAgentId !== null ? urlAgentId === agent.id : isCurrentAgent;
  const highlightable =
    appPosition.isAgent() ||
    appPosition.isNewSession() ||
    appPosition.isChat() ||
    appPosition.isSharedChat();

  const agentLink = appPosition.linkToAgent(agent.id);

  async function handleClick(event: React.MouseEvent<HTMLElement>) {
    agentLink.onClick(event);
    if (isActuallyPinned || !canWritePins) return;
    await togglePinnedAgent(agent, true);
  }

  return (
    <SortableItem id={agent.id}>
      <Hoverable.Root group="PinnedAgentButton/unpin-agent">
        <SidebarTab
          icon={() => <AgentAvatar agent={agent} />}
          href={agentLink.href}
          onClick={handleClick}
          selected={highlightable && isOpenAgent}
          rightChildren={
            // Hide unpin button for current agent since auto-pin would immediately re-pin
            !isCurrentAgent && (
              <Hoverable.Item group="PinnedAgentButton/unpin-agent">
                <Button
                  icon={SvgX}
                  prominence="internal"
                  size="sm"
                  // Until the saved pins load, a write could drop them.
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
    </SortableItem>
  );
}

interface PinnedAgentsSectionProps {
  sensors: SensorDescriptor<SensorOptions>[];
}

/** The Chat sidebar's pinned agents, to open and reorder. */
export default function PinnedAgentsSection({
  sensors,
}: PinnedAgentsSectionProps) {
  const t = useTranslations("sidebar");
  const tAgents = useTranslations("agents");
  const { isLoading: isLoadingAgents } = useAgents();
  const activeAgent = useActiveAgent();
  const {
    pinnedAgents,
    updatePinnedAgents,
    isLoading: isLoadingPinnedAgents,
  } = usePinnedAgents();

  const [visibleAgents, currentAgentIsPinned] = useMemo(
    () => buildVisibleAgents(pinnedAgents, activeAgent),
    [pinnedAgents, activeAgent]
  );
  const visibleAgentIds = useMemo(
    () => visibleAgents.map((agent) => agent.id),
    [visibleAgents]
  );

  const handleAgentDragEnd = useCallback(
    (event: DragEndEvent) => {
      const { active, over } = event;
      if (!over) return;
      if (active.id === over.id) return;

      const activeIndex = visibleAgentIds.findIndex(
        (agentId) => agentId === active.id
      );
      const overIndex = visibleAgentIds.findIndex(
        (agentId) => agentId === over.id
      );

      if (activeIndex === -1 || overIndex === -1) return;

      // `visibleAgents` ends with the current agent while it is unpinned.
      // Dragging that agent pins it; dragging a pinned one only reorders the
      // pins.
      const reordered = arrayMove(visibleAgents, activeIndex, overIndex);
      const unpinnedCurrentId =
        activeAgent && !currentAgentIsPinned ? activeAgent.id : null;
      const newPinnedAgents =
        unpinnedCurrentId === null || active.id === unpinnedCurrentId
          ? reordered
          : reordered.filter((agent) => agent.id !== unpinnedCurrentId);

      // A failed save reverts the order; say so rather than fail silently.
      updatePinnedAgents(newPinnedAgents).catch(() =>
        toast.error(tAgents("card.pinFailed.message"))
      );
    },
    [
      visibleAgentIds,
      visibleAgents,
      updatePinnedAgents,
      tAgents,
      activeAgent,
      currentAgentIsPinned,
    ]
  );

  const isLoading = isLoadingAgents || isLoadingPinnedAgents;
  if (!isLoading && visibleAgents.length === 0) return null;

  return (
    <div data-testid="AppSidebar/pinned-agents">
      <DndContext
        sensors={sensors}
        collisionDetection={closestCenter}
        onDragEnd={handleAgentDragEnd}
      >
        <SidebarLayouts.Section title={t("appSidebar.pinnedAgents.title")}>
          <SortableContext
            items={visibleAgentIds}
            strategy={verticalListSortingStrategy}
          >
            {isLoading ? (
              <SidebarLoader count={3} />
            ) : (
              visibleAgents.map((visibleAgent) => (
                <PinnedAgentButton key={visibleAgent.id} agent={visibleAgent} />
              ))
            )}
          </SortableContext>
        </SidebarLayouts.Section>
      </DndContext>
    </div>
  );
}
