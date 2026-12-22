"use client";

import { useState, type ReactNode } from "react";
import { useTranslations } from "next-intl";
import {
  Button,
  Text,
  useCreateModal,
  type DropdownAction,
  type DropdownMenuItem,
} from "@opal/components";
import { ConfirmationModalLayout, Section, toast } from "@opal/layouts";
import {
  SvgArrowUpRight,
  SvgBarChart,
  SvgEdit,
  SvgEye,
  SvgEyeOff,
  SvgShare,
  SvgTrash,
} from "@opal/icons";
import { useNavigation } from "@opal/navigation";
import { escapeMarkdown, markdown } from "@opal/utils";
import { ShareAgentModal } from "@/lib/agents/components/ShareAgentModal";
import { useRefreshAgentLists } from "@/lib/agents/hooks";
import { toggleAgentListed } from "@/lib/agents/svc";
import type { MinimalAgent } from "@/lib/agents/types";
import { can } from "@/lib/permissions/resource-actions";
import { useTierAtLeast } from "@/lib/tiers/hooks";
import { Tier } from "@/lib/tiers/types";

/** The admin editor of an agent. */
export function adminAgentEditHref(
  agentId: number
): `/app/customize/agents/${number}/edit?admin=true` {
  return `/app/customize/agents/${agentId}/edit?admin=true`;
}

interface AdminAgentMenuOptions<T extends MinimalAgent> {
  onOpen: (agent: T) => void;
  onDelete: (agent: T) => void;
}

type MenuItem<T> = (agent: T) => DropdownAction | null;

export interface AdminAgentMenu<T extends MinimalAgent> {
  open: MenuItem<T>;
  edit: MenuItem<T>;
  share: MenuItem<T>;
  visibility: MenuItem<T>;
  stats: MenuItem<T>;
  remove: MenuItem<T>;
  /** The "…" menu of an agent's row. */
  menu: (agent: T) => DropdownMenuItem[];
  modals: ReactNode;
}

/** The admin actions of an agent, for its row's "…" menu and its admin
 * page: open, edit, share, list or unlist, stats and delete. */
export function useAdminAgentMenu<T extends MinimalAgent>({
  onOpen,
  onDelete,
}: AdminAgentMenuOptions<T>): AdminAgentMenu<T> {
  const t = useTranslations("admin.agents");
  const tableCopy = useTranslations("skills.adminTable");
  const navigation = useNavigation();
  const businessTier = useTierAtLeast(Tier.BUSINESS);
  const refreshLists = useRefreshAgentLists();
  const shareModal = useCreateModal();
  const unlistModal = useCreateModal();
  const [shareTarget, setShareTarget] = useState<number | null>(null);
  const [unlistTarget, setUnlistTarget] = useState<MinimalAgent | null>(null);
  const [saving, setSaving] = useState(false);

  async function setListed(agent: MinimalAgent, close: () => void) {
    setSaving(true);
    try {
      await toggleAgentListed(agent.id, agent.is_listed);
      await refreshLists();
      toast.success(
        t("rowActions.updateSuccess.message", { name: agent.name })
      );
      close();
    } catch (error) {
      toast.error(
        error instanceof Error
          ? error.message
          : t("rowActions.genericError.message")
      );
    } finally {
      setSaving(false);
    }
  }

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
          onSelect: () => navigation.go(adminAgentEditHref(agent.id)),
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
  const visibility: MenuItem<T> = (agent) =>
    can(agent, "list")
      ? {
          kind: "action",
          id: "visibility",
          icon: agent.is_listed ? SvgEyeOff : SvgEye,
          title: agent.is_listed
            ? t("rowActions.unlistItem.title")
            : t("rowActions.listItem.title"),
          disabled: saving,
          onSelect: () => {
            if (!agent.is_listed) {
              void setListed(agent, () => undefined);
              return;
            }
            setUnlistTarget(agent);
            unlistModal.toggle(true);
          },
        }
      : null;
  const stats: MenuItem<T> = (agent) =>
    businessTier && can(agent, "view_stats")
      ? {
          kind: "action",
          id: "stats",
          icon: SvgBarChart,
          title: t("rowActions.statsItem.title"),
          onSelect: () => navigation.go(`/ee/agents/stats/${agent.id}`),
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
    const items: DropdownMenuItem[] = [open, edit, share, visibility, stats]
      .map((item) => item(agent))
      .filter((item) => item !== null);
    const deleteItem = remove(agent);
    if (deleteItem) items.push({ kind: "group", items: [deleteItem] });
    return items;
  }

  const modals = (
    <>
      {shareTarget !== null && (
        <shareModal.Provider>
          <ShareAgentModal agentId={shareTarget} />
        </shareModal.Provider>
      )}
      <unlistModal.Provider>
        <ConfirmationModalLayout
          icon={SvgEyeOff}
          title={markdown(
            t("unlistModal.header.title", {
              name: escapeMarkdown(unlistTarget?.name ?? ""),
            })
          )}
          onClose={saving ? undefined : () => unlistModal.toggle(false)}
          submit={
            <Button
              disabled={saving || unlistTarget === null}
              onClick={() => {
                if (unlistTarget)
                  void setListed(unlistTarget, () => unlistModal.toggle(false));
              }}
            >
              {t("unlistModal.submitButton.label")}
            </Button>
          }
        >
          <Section gap={0.5} alignItems="start" height="auto">
            <Text as="p" color="text-03">
              {t("unlistModal.body.description")}
            </Text>
            <Text as="p" color="text-03">
              {t("modals.accessNote.description")}
            </Text>
          </Section>
        </ConfirmationModalLayout>
      </unlistModal.Provider>
    </>
  );

  return { open, edit, share, visibility, stats, remove, menu, modals };
}
