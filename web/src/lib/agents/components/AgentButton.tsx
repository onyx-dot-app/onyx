"use client";

import React, { useEffect, useRef } from "react";
import { useTranslations } from "next-intl";
import { MinimalAgent } from "@/lib/agents/types";
import { usePinnedAgents, useActiveAgent } from "@/lib/agents/hooks";
import { noProp } from "@/lib/utils";
import { SidebarTab, Button } from "@opal/components";
import { isFixtureId } from "@/lib/dev/fixtureIds";
import { useSortable } from "@dnd-kit/sortable";
import { CSS } from "@dnd-kit/utilities";
import useOnMount from "@/hooks/useOnMount";
import AgentAvatar from "@/refresh-components/avatars/AgentAvatar";
import { SvgX } from "@opal/icons";
import { Hoverable } from "@opal/core";
import { useAppPosition } from "@/lib/navigation/hooks";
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
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- records the drag so the drop click does not follow the sidebar link
  useEffect(() => {
    if (isDragging) dragged.current = true;
  }, [isDragging]);

  if (!isMounted) {
    return <div className="flex items-center group">{children}</div>;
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
      className="flex items-center group"
    >
      {children}
    </div>
  );
}

export interface AgentButtonProps {
  agent: MinimalAgent;
}

export function AgentButton({ agent }: AgentButtonProps) {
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

  const agentLink = appPosition.linkToAgent(agent.id);

  async function handleClick(event: React.MouseEvent<HTMLElement>) {
    agentLink.onClick(event);
    if (isActuallyPinned) return;
    await togglePinnedAgent(agent, true);
  }

  return (
    <SortableItem id={agent.id}>
      <Hoverable.Root group="AgentButton/unpin-agent">
        <SidebarTab
          key={agent.id}
          icon={() => <AgentAvatar agent={agent} />}
          href={agentLink.href}
          onClick={handleClick}
          selected={appPosition.isAgentTabHighlightable() && isOpenAgent}
          rightChildren={
            // Hide unpin button for current agent since auto-pin would immediately re-pin
            !isCurrentAgent && (
              <Hoverable.Item group="AgentButton/unpin-agent">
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
