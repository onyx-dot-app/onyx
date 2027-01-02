"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { useCreateModal, type DropdownMenuItem } from "@opal/components";
import { SvgArrowUpRight, SvgEdit, SvgShare, SvgTrash } from "@opal/icons";
import { useNavigation } from "@opal/navigation";
import { ShareAgentModal } from "@/lib/agents/components/ShareAgentModal";
import type { AdminAgent } from "@/lib/agents/types";
import { agentEditHref } from "@/lib/customize/paths";
import { can } from "@/lib/permissions/resource-actions";

/** The admin actions of an agent, for its row's "…" menu: open, edit, share
 * and delete. The share dialog renders outside the table, so its clicks and
 * keys do not reach the row. */
export function useAdminAgentMenu({
  onOpen,
  onDelete,
}: {
  onOpen: (agent: AdminAgent) => void;
  onDelete: (agent: AdminAgent) => void;
}) {
  const t = useTranslations("admin.agents");
  const tableCopy = useTranslations("skills.adminTable");
  const navigation = useNavigation();
  const shareModal = useCreateModal();
  const [shareTarget, setShareTarget] = useState<number | null>(null);

  function menu(agent: AdminAgent): DropdownMenuItem[] {
    const items: DropdownMenuItem[] = [
      {
        kind: "action",
        id: "open",
        icon: SvgArrowUpRight,
        title: tableCopy("viewDetails"),
        onSelect: () => onOpen(agent),
      },
    ];
    if (can(agent, "edit"))
      items.push({
        kind: "action",
        id: "edit",
        icon: SvgEdit,
        title: t("rowActions.editAgentButton.label"),
        onSelect: () => navigation.go(agentEditHref(agent.id, "admin")),
      });
    if (can(agent, "share"))
      items.push({
        kind: "action",
        id: "share",
        icon: SvgShare,
        title: t("rowActions.shareItem.title"),
        onSelect: () => {
          setShareTarget(agent.id);
          shareModal.toggle(true);
        },
      });
    if (!agent.builtin_persona && can(agent, "delete"))
      items.push({
        kind: "group",
        items: [
          {
            kind: "action",
            id: "delete",
            icon: SvgTrash,
            danger: true,
            title: t("rowActions.deleteItem.title"),
            onSelect: () => onDelete(agent),
          },
        ],
      });
    return items;
  }

  const modals = shareTarget !== null && (
    <shareModal.Provider>
      <ShareAgentModal agentId={shareTarget} />
    </shareModal.Provider>
  );

  return { menu, modals };
}
