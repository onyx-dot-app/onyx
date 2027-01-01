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
import { Button, Hoverable, SidebarTab } from "@opal/components";
import { SvgChevronDown, SvgChevronUp, SvgX } from "@opal/icons";
import { SidebarLayouts, toast } from "@opal/layouts";
import { SidebarLoader } from "@opal/loaders";
import useOnMount from "@/hooks/useOnMount";
import {
  resetNewChatChip,
  useActiveAgent,
  useSidebarHighlight,
  usePinnedAgents,
} from "@/lib/agents/hooks";
import type { MinimalAgent } from "@/lib/agents/types";
import { DEFAULT_AVATAR_SIZE_PX } from "@/lib/constants";
import { isFixtureId } from "@/lib/dev/fixtureIds";
import { useAppPosition } from "@/lib/navigation/hooks";
import { noProp } from "@/lib/utils";
import AgentAvatar from "@/refresh-components/avatars/AgentAvatar";

// How many pinned agents show before "Show more".
const COLLAPSED_COUNT = 5;

// The arrows have the avatars' size, so the label lines up with the names.
function ShowMoreIcon() {
  return <SvgChevronDown size={DEFAULT_AVATAR_SIZE_PX} />;
}

function ShowLessIcon() {
  return <SvgChevronUp size={DEFAULT_AVATAR_SIZE_PX} />;
}

interface PinnedAgentRowProps {
  agent: MinimalAgent;
  selected: boolean;
  canWritePins: boolean;
  /** The extra row of a collapsed list: an agent dropped there would hide. */
  noDrop: boolean;
  unpin: (agent: MinimalAgent) => void;
}

function PinnedAgentRow({
  agent,
  selected,
  canWritePins,
  noDrop,
  unpin,
}: PinnedAgentRowProps) {
  const t = useTranslations("agents.modals");
  const mounted = useOnMount();
  const link = useAppPosition().linkToAgent(agent.id);
  const {
    attributes,
    listeners,
    setNodeRef,
    setActivatorNodeRef,
    transform,
    isDragging,
  } = useSortable({
    id: agent.id,
    disabled: {
      draggable: isFixtureId(agent.id),
      droppable: noDrop || isFixtureId(agent.id),
    },
  });

  const sortable = mounted && {
    // The row is the drag handle, so a key pressed on its link or its unpin
    // button acts on that element and does not start a drag.
    ref: (node: HTMLDivElement | null) => {
      setNodeRef(node);
      setActivatorNodeRef(node);
    },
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
            // A click on the open agent chat's row starts it again.
            if (event.defaultPrevented) resetNewChatChip();
          }}
          selected={selected}
          rightChildren={
            <Hoverable.Item group="PinnedAgentRow/unpin">
              <Button
                icon={SvgX}
                prominence="internal"
                size="sm"
                disabled={!canWritePins || isFixtureId(agent.id)}
                onClick={noProp(() => unpin(agent))}
                tooltip={t("agentButton.unpin.tooltip")}
              />
            </Hoverable.Item>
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

/** The pinned agents, the first ones until "Show more". The agent in use
 * keeps its row while the list is collapsed. An agent in use that is not
 * pinned has no row: the chat's title names it, and only Pin pins. The
 * Assistant (id 0) never shows. */
export default function PinnedAgentsSection({
  sensors,
}: PinnedAgentsSectionProps) {
  const t = useTranslations();
  const highlighted = useSidebarHighlight().pinnedAgentId;
  const activeAgentId = useActiveAgent()?.id;
  const {
    pinnedAgents,
    togglePinnedAgent,
    updatePinnedAgents,
    canWritePins,
    isLoading,
  } = usePinnedAgents();
  // A pointer drop fires one click on the link under it; this swallows it.
  const dragged = useRef(false);
  const pinFailed = () => toast.error(t("agents.card.pinFailed.message"));

  // The hook queues the writes of every caller in order.
  function unpin(agent: MinimalAgent) {
    togglePinnedAgent(agent, false).catch(pinFailed);
  }

  const visibleAgents = pinnedAgents.filter((agent) => agent.id !== 0);
  const ids = visibleAgents.map((agent) => agent.id);
  const [expanded, setExpanded] = useState(false);
  const firstAgents = visibleAgents.filter(
    (agent, index) => index < COLLAPSED_COUNT || agent.id === activeAgentId
  );
  // "Show more" takes a row itself, so it never hides only one agent.
  const collapsible = visibleAgents.length - firstAgents.length > 1;
  const collapsed = collapsible && !expanded;
  const shownAgents = collapsed ? firstAgents : visibleAgents;

  function handleDragEnd({ active, over }: DragEndEvent) {
    const from = ids.indexOf(Number(active.id));
    const to = over ? ids.indexOf(Number(over.id)) : -1;
    if (from === -1 || to === -1 || from === to) return;
    // A drop can change which agents would hide, so a full list stays full.
    if (!collapsed) setExpanded(true);
    // The server never saves the Assistant (id 0) as a pin.
    updatePinnedAgents(arrayMove(visibleAgents, from, to)).catch(pinFailed);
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
          <SortableContext
            items={shownAgents.map((agent) => agent.id)}
            strategy={verticalListSortingStrategy}
          >
            {isLoading ? (
              <SidebarLoader count={3} />
            ) : (
              shownAgents.map((agent, index) => (
                <PinnedAgentRow
                  key={agent.id}
                  agent={agent}
                  selected={highlighted === agent.id}
                  canWritePins={canWritePins}
                  noDrop={collapsed && index >= COLLAPSED_COUNT}
                  unpin={unpin}
                />
              ))
            )}
          </SortableContext>
          {!isLoading && collapsible && (
            <SidebarTab
              icon={expanded ? ShowLessIcon : ShowMoreIcon}
              onClick={() => setExpanded(!expanded)}
            >
              {expanded
                ? t("sidebar.appSidebar.pinnedAgents.showLess.label")
                : t("sidebar.appSidebar.pinnedAgents.showMore.label")}
            </SidebarTab>
          )}
        </SidebarLayouts.Section>
      </DndContext>
    </div>
  );
}
