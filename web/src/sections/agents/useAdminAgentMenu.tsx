"use client";

import { useState, type ReactNode } from "react";
import { useTranslations } from "next-intl";
import {
  useCreateModal,
  type DropdownAction,
  type DropdownMenuItem,
} from "@opal/components";
import { SvgArrowUpRight, SvgEdit, SvgShare, SvgTrash } from "@opal/icons";
import { useNavigation } from "@opal/navigation";
import { ShareAgentModal } from "@/lib/agents/components/ShareAgentModal";
import type { MinimalAgent } from "@/lib/agents/types";
import { agentEditHref } from "@/lib/customize/paths";
import { can } from "@/lib/permissions/resource-actions";

interface AdminAgentMenuOptions<T extends MinimalAgent> {
  onOpen: (agent: T) => void;
  onDelete: (agent: T) => void;
}

type MenuItem<T> = (agent: T) => DropdownAction | null;

export interface AdminAgentMenu<T extends MinimalAgent> {
  /** The "…" menu of an agent's row. */
  menu: (agent: T) => DropdownMenuItem[];
  modals: ReactNode;
}

/** The admin actions of an agent, for its row's "…" menu: open, edit, share
 * and delete. */
export function useAdminAgentMenu<T extends MinimalAgent>({
  onOpen,
  onDelete,
}: AdminAgentMenuOptions<T>): AdminAgentMenu<T> {
  const t = useTranslations("admin.agents");
  const tableCopy = useTranslations("skills.adminTable");
  const navigation = useNavigation();
  const shareModal = useCreateModal();
  const [shareTarget, setShareTarget] = useState<number | null>(null);

  const open: MenuItem<T> = (agent) => ({
    kind: "action",
    id: "open",
    icon: SvgArrowUpRight,
    title: tableCopy("viewDetails"),
    onSelect: () => onOpen(agent),
  });
  const edit: MenuItem<T> = (agent) =>
    can(agent, "edit")
      ? {
          kind: "action",
          id: "edit",
          icon: SvgEdit,
          title: t("rowActions.editAgentButton.label"),
          onSelect: () => navigation.go(agentEditHref(agent.id, "admin")),
        }
      : null;
  const share: MenuItem<T> = (agent) =>
    can(agent, "share")
      ? {
          kind: "action",
          id: "share",
          icon: SvgShare,
          title: t("rowActions.shareItem.title"),
          onSelect: () => {
            setShareTarget(agent.id);
            shareModal.toggle(true);
          },
        }
      : null;
  const remove: MenuItem<T> = (agent) =>
    !agent.builtin_persona && can(agent, "delete")
      ? {
          kind: "action",
          id: "delete",
          icon: SvgTrash,
          danger: true,
          title: t("rowActions.deleteItem.title"),
          onSelect: () => onDelete(agent),
        }
      : null;

  function menu(agent: T): DropdownMenuItem[] {
    const items: DropdownMenuItem[] = [open, edit, share]
      .map((item) => item(agent))
      .filter((item) => item !== null);
    const deleteItem = remove(agent);
    if (deleteItem) items.push({ kind: "group", items: [deleteItem] });
    return items;
  }

  const modals = shareTarget !== null && (
    <shareModal.Provider>
      <ShareAgentModal agentId={shareTarget} />
    </shareModal.Provider>
  );

  return { menu, modals };
}
