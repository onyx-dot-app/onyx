"use client";

import { useTranslations } from "next-intl";
import { useCreateModal, type DropdownMenuItem } from "@opal/components";
import { toast } from "@opal/layouts";
import {
  SvgBarChart,
  SvgBubbleText,
  SvgEdit,
  SvgPinned,
  SvgShare,
  SvgXCircle,
} from "@opal/icons";
import { useNavigation } from "@opal/navigation";
import type { IconFunctionComponent } from "@opal/types";
import { ShareAgentModal } from "@/lib/agents/components/ShareAgentModal";
import { useAgentEnablement, usePinnedAgents } from "@/lib/agents/hooks";
import { isFixtureId } from "@/lib/dev/fixtureIds";
import type { MinimalAgent } from "@/lib/agents/types";
import { useAppPosition } from "@/lib/navigation/hooks";
import { can } from "@/lib/permissions/resource-actions";
import { useTierAtLeast } from "@/lib/tiers/hooks";
import { Tier } from "@/lib/tiers/types";
import type { Placement } from "@/lib/customize/placement";
import MoreMenu from "@/sections/customize/MoreMenu";
import { RowControl } from "@/sections/customize/PlacementRow";

/** What a user can do with an agent, for its card's menu and its page's
 * header. An action the user cannot take is null. `placement` gives Add and
 * Disable, as for a plugin. */
export function useAgentActions(
  agent: MinimalAgent,
  placement: Placement | null
) {
  const t = useTranslations("agents");
  const placementCopy = useTranslations("customize.catalog.placement");
  const enablement = useAgentEnablement();
  const pending = enablement.isPending(agent.id) || isFixtureId(agent.id);
  const required =
    placement?.notes.some((note) => note.kind === "required") ?? false;
  const appPosition = useAppPosition();
  const navigation = useNavigation();
  const pins = usePinnedAgents();
  const { pinnedAgents, togglePinnedAgent } = pins;
  const canWritePins = pins.canWritePins && !isFixtureId(agent.id);
  const pinned = pinnedAgents.some(
    (pinnedAgent) => pinnedAgent.id === agent.id
  );
  const enterpriseTier = useTierAtLeast(Tier.ENTERPRISE);
  const shareModal = useCreateModal();

  // A failed pin write reverts the pin; say so rather than fail silently.
  async function setPinned(next: boolean) {
    try {
      await togglePinnedAgent(agent, next);
    } catch {
      toast.error(t("card.pinFailed.message"));
    }
  }
  // Starting a chat pins the agent.
  function startChat() {
    if (canWritePins && !pinned) void setPinned(true);
    appPosition.openAgent(agent.id);
  }
  const action = (
    id: string,
    icon: IconFunctionComponent,
    title: string,
    onSelect: () => void
  ): DropdownMenuItem => ({ kind: "action", id, icon, title, onSelect });

  return {
    startChat,
    /** Adds the agent; null when it is on or the user cannot add it. */
    enable:
      placement?.primary === "enable"
        ? () => void enablement.setEnabled(agent, true)
        : null,
    enablePending: pending,
    /** Disable, or a Disable that explains Required; null otherwise. */
    disable: required
      ? {
          ...action(
            "required",
            SvgXCircle,
            placementCopy("actions.disable"),
            () => undefined
          ),
          disabled: true,
          tooltip: placementCopy("requiredByOrganization", { kind: "agent" }),
        }
      : placement?.removable
        ? {
            ...action(
              "disable",
              SvgXCircle,
              placementCopy("actions.disable"),
              () => void enablement.setEnabled(agent, false)
            ),
            disabled: pending,
          }
        : null,
    /** Pins the agent; null when it is pinned or pins cannot be written. */
    addPin: canWritePins && !pinned ? () => void setPinned(true) : null,
    chat: action(
      "chat",
      SvgBubbleText,
      t("modals.viewer.links.chat"),
      startChat
    ),
    pin: canWritePins
      ? action(
          "pin",
          SvgPinned,
          pinned ? t("card.unpin.tooltip") : t("card.pin.tooltip"),
          () => void setPinned(!pinned)
        )
      : null,
    edit: can(agent, "edit")
      ? (`/app/customize/agents/${agent.id}/edit` as const)
      : null,
    share: can(agent, "share") ? () => shareModal.toggle(true) : null,
    stats:
      can(agent, "view_stats") && enterpriseTier
        ? action("stats", SvgBarChart, t("card.viewStats.tooltip"), () =>
            navigation.go(`/ee/agents/stats/${agent.id}`)
          )
        : null,
    modal: shareModal.isOpen && (
      <shareModal.Provider>
        <ShareAgentModal agentId={agent.id} />
      </shareModal.Provider>
    ),
  } as const;
}

/** The controls of an agent's row: its "+" to add it, then its "…" menu. */
export function AgentRowControl({
  agent,
  placement,
}: {
  agent: MinimalAgent;
  placement: Placement;
}) {
  const t = useTranslations("agents");
  const catalogCopy = useTranslations("customize.catalog");
  const navigation = useNavigation();
  const actions = useAgentActions(agent, placement);
  const { edit, share } = actions;
  const items = [
    actions.chat,
    actions.pin,
    edit &&
      ({
        kind: "action",
        id: "edit",
        icon: SvgEdit,
        title: t("card.edit.tooltip"),
        onSelect: () => navigation.go(edit),
      } satisfies DropdownMenuItem),
    share &&
      ({
        kind: "action",
        id: "share",
        icon: SvgShare,
        title: t("card.share.tooltip"),
        onSelect: share,
      } satisfies DropdownMenuItem),
    actions.stats,
    actions.disable,
  ].filter((item): item is DropdownMenuItem => Boolean(item));
  return (
    <>
      {actions.modal}
      <RowControl
        id={String(agent.id)}
        name={agent.name}
        verb="enable"
        placement={placement}
        onPrimary={actions.enable ?? undefined}
        disabled={actions.enablePending}
        menu={
          <MoreMenu
            label={catalogCopy("state.menuLabel", { name: agent.name })}
            items={items}
          />
        }
      />
    </>
  );
}
