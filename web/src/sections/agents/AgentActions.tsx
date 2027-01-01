"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { useCreateModal, type DropdownMenuItem } from "@opal/components";
import { toast } from "@opal/layouts";
import {
  SvgBubbleText,
  SvgEdit,
  SvgPinned,
  SvgShare,
  SvgXCircle,
} from "@opal/icons";
import { useNavigation } from "@opal/navigation";
import type { IconFunctionComponent } from "@opal/types";
import { ShareAgentModal } from "@/lib/agents/components/ShareAgentModal";
import { useAgentStates, usePinnedAgents } from "@/lib/agents/hooks";
import { setAgentEnabled } from "@/lib/agents/svc";
import { isFixtureId } from "@/lib/dev/fixtureIds";
import type { MinimalAgent } from "@/lib/agents/types";
import { useAppPosition } from "@/lib/navigation/hooks";
import { can } from "@/lib/permissions/resource-actions";
import { usePanel } from "@/lib/customize/hooks";
import { agentEditHref } from "@/lib/customize/paths";
import type { Placement } from "@/lib/customize/placement";
import MoreMenu from "@/sections/customize/MoreMenu";
import { RowControl } from "@/sections/customize/PlacementRow";
import { useUser } from "@/providers/UserProvider";

/** What a user can do with an agent, for its card's menu and its page's
 * header. An action the user cannot take is null. */
export function useAgentActions(
  agent: MinimalAgent,
  placement: Placement | null
) {
  const t = useTranslations("agents");
  const placementCopy = useTranslations("customize.catalog.placement");
  const { refresh: refreshStates } = useAgentStates();
  const { refreshUser } = useUser();
  const [saving, setSaving] = useState(false);
  const pending = saving || isFixtureId(agent.id);
  const required = placement?.notes.some((note) => note.kind === "required");
  const appPosition = useAppPosition();
  const panel = usePanel();
  const pins = usePinnedAgents();
  const { pinnedAgents, togglePinnedAgent } = pins;
  const canWritePins = pins.canWritePins && !isFixtureId(agent.id);
  const pinned = pinnedAgents.some(
    (pinnedAgent) => pinnedAgent.id === agent.id
  );
  const shareModal = useCreateModal();

  // A failed pin write reverts the pin; say so rather than fail silently.
  // The pin list does not turn on an agent the user disabled, so pinning one
  // that is off adds it first.
  async function setPinned(next: boolean) {
    try {
      if (next && placement?.primary === "enable") {
        await setAgentEnabled(agent.id, true);
        await refreshStates();
      }
      await togglePinnedAgent(agent, next);
    } catch {
      toast.error(t("card.pinFailed.message"));
    }
  }
  // Disable also unpins the agent.
  async function setEnabled(enabled: boolean) {
    setSaving(true);
    try {
      await setAgentEnabled(agent.id, enabled);
      if (!enabled) await pins.dropCachedPin(agent.id);
      await Promise.all([refreshStates(), enabled || refreshUser()]);
    } catch (error) {
      toast.error(error instanceof Error ? error.message : String(error));
    } finally {
      setSaving(false);
    }
  }
  // Only Pin pins; a chat leaves the user's pins and agent states alone.
  function startChat() {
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
    enable:
      placement?.primary === "enable" ? () => void setEnabled(true) : null,
    /** Disable as a button, such as the toggle of the agent's page. */
    turnOff:
      placement?.removable && !required ? () => void setEnabled(false) : null,
    pending,
    required,
    disable:
      required || placement?.removable
        ? {
            ...action(
              required ? "required" : "disable",
              SvgXCircle,
              placementCopy("actions.disable"),
              () => void (required || setEnabled(false))
            ),
            disabled: required || pending,
            tooltip: required
              ? placementCopy("requiredByOrganization", { kind: "agent" })
              : undefined,
          }
        : null,
    chat: action(
      "chat",
      SvgBubbleText,
      t("modals.viewer.links.chat"),
      startChat
    ),
    pin: canWritePins
      ? {
          ...action(
            "pin",
            SvgPinned,
            pinned ? t("card.unpin.tooltip") : t("card.pin.tooltip"),
            () => void setPinned(!pinned)
          ),
          // A pin during Disable would read the old placement.
          disabled: pending,
        }
      : null,
    edit: can(agent, "edit") ? agentEditHref(agent.id, panel) : null,
    share: can(agent, "share") ? () => shareModal.toggle(true) : null,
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
        disabled={actions.pending}
        menu={
          <MoreMenu
            label={catalogCopy("state.menuLabel", { name: agent.name })}
            items={items}
            // Each item on one line, also in longer languages.
            width={60}
          />
        }
      />
    </>
  );
}
