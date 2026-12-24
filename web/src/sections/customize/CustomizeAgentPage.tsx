"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { useSWRConfig } from "swr";
import { Button, Text } from "@opal/components";
import { SvgShare, SvgTrash } from "@opal/icons";
import { ConfirmationModalLayout, Section, toast } from "@opal/layouts";
import { useNavigation, useSearchParams } from "@opal/navigation";
import {
  useAgent,
  useAgentStates,
  useRefreshAgentLists,
} from "@/lib/agents/hooks";
import {
  deleteAgent,
  patchAgent,
  updateAgentAvatar,
  uploadFile,
  type AgentAvatarChange,
} from "@/lib/agents/svc";
import type { FullAgent } from "@/lib/agents/types";
import { checkUserOwnsAgent } from "@/lib/agents/utils";
import {
  agentEditHref,
  agentPageHref,
  agentPageTabHref,
  parseAgentPageTab,
  type AgentEditableTab,
  type AgentPageTab,
} from "@/lib/customize/paths";
import { isOrganizationSource, placeItem } from "@/lib/customize/placement";
import { can } from "@/lib/permissions/resource-actions";
import { useTierAtLeast } from "@/lib/tiers/hooks";
import { Tier } from "@/lib/tiers/types";
import { useUser } from "@/providers/UserProvider";
import { useMemberIntegrations } from "@/lib/integrations/hooks";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import useUnsavedChangesGuard from "@/hooks/useUnsavedChangesGuard";
import AgentAvatar from "@/refresh-components/avatars/AgentAvatar";
import { useAgentActions } from "@/sections/agents/AgentActions";
import AgentAvatarPicker from "@/sections/agents/AgentAvatarPicker";
import AgentStats from "@/sections/agents/AgentStats";
import {
  InstructionsView,
  KnowledgeView,
  SettingsView,
  ToolsView,
  knowledgeCount,
  toolsCount,
  useAgentOverviewFacts,
} from "@/sections/agents/AgentTabViews";
import {
  InstructionsFields,
  KnowledgeFields,
  OverviewFields,
  SettingsFields,
  ToolsFields,
} from "@/sections/agents/editor/AgentFields";
import AgentEditor, {
  type AgentDraft,
} from "@/sections/agents/editor/AgentEditor";
import { useBuiltInTools } from "@/sections/agents/editor/agentForm";
import { useAdminAgentMenu } from "@/sections/agents/useAdminAgentMenu";
import CustomizePanel, {
  type DetailHeader,
  type DetailTab,
} from "@/sections/customize/CustomizePanel";
import { DetailOverview } from "@/sections/customize/CustomizeDetailLayout";
import { useSourceText } from "@/sections/customize/PlacementRow";
import {
  customizeListPath,
  useListCrumb,
} from "@/sections/customize/useListCrumb";
import UnsavedChangesModal from "@/sections/modals/UnsavedChangesModal";

/** The headline's icon size: one line less 4px, as the trail's chevrons. */
const HEADER_AVATAR_PX = 32;

/** The agent's avatar in the page header. An editor clicks it to pick a new
 * one, which saves at once. */
function HeaderAvatar({
  agent,
  editable,
}: {
  agent: FullAgent;
  editable: boolean;
}) {
  const t = useTranslations("agents");
  const { mutate } = useSWRConfig();
  const avatar = <AgentAvatar agent={agent} size={HEADER_AVATAR_PX} />;
  if (!editable) return avatar;

  async function save(change: AgentAvatarChange): Promise<boolean> {
    try {
      await updateAgentAvatar(agent.id, change);
    } catch (error) {
      toast.error(
        error instanceof Error ? error.message : t("page.avatar.saveFailed")
      );
      return false;
    }
    // The agent and every list that shows its avatar.
    await mutate(
      (key) =>
        typeof key === "string" &&
        (key.startsWith(SWR_KEYS.agents) ||
          key.startsWith(SWR_KEYS.adminPersona))
    );
    return true;
  }

  return (
    <AgentAvatarPicker
      name={agent.name}
      iconName={agent.icon_name ?? null}
      hasImage={!!agent.uploaded_image_id}
      onUpload={async (file) => {
        const fileId = await uploadFile(file);
        if (!fileId) {
          toast.error(t("page.avatar.saveFailed"));
          return false;
        }
        return save({ uploaded_image_id: fileId, icon_name: null });
      }}
      onPickIcon={(iconName) =>
        void save({ uploaded_image_id: null, icon_name: iconName })
      }
    >
      <Button
        prominence="tertiary"
        size="lg"
        aria-label={t("page.avatar.change")}
        tooltip={t("page.avatar.change")}
        icon={() => avatar}
      />
    </AgentAvatarPicker>
  );
}

/** The panel whose agents list the page sits under. */
type AgentPageFrom = "customize" | "admin";

function AgentPanel({
  agent,
  from,
  refresh,
}: {
  agent: FullAgent;
  from: AgentPageFrom;
  /** Reloads the agent; false when the reload failed. */
  refresh: () => Promise<boolean>;
}) {
  const t = useTranslations("agents");
  const tabCopy = useTranslations("agents.page.tabs");
  const editCopy = useTranslations("agents.page.edit");
  const skillPage = useTranslations("customize.skillPage");
  const headerCopy = useTranslations("customize.detail.header");
  const catalogCopy = useTranslations("customize.catalog");
  const crumb = useListCrumb("agents");
  const navigation = useNavigation();
  const searchParams = useSearchParams();
  const enterpriseTier = useTierAtLeast(Tier.ENTERPRISE);
  const { user } = useUser();
  const { stateOf, guest } = useAgentStates();
  const refreshAgents = useRefreshAgentLists();
  const sourceText = useSourceText();
  const overviewFacts = useAgentOverviewFacts();
  const { tools, isLoading: toolsLoading } = useBuiltInTools();
  const mine = checkUserOwnsAgent(user, agent);
  const placement = placeItem({
    kind: "agent",
    agent,
    mine,
    state: stateOf(agent.id),
    guest,
  });
  const actions = useAgentActions(agent, placement);
  const admin = from === "admin";
  const listPath = customizeListPath("agents", from);
  const adminMenu = useAdminAgentMenu({
    onOpen: () => undefined,
    onDelete: () => setDeleting(true),
  });
  const [deleting, setDeleting] = useState(false);
  const [dirty, setDirty] = useState(false);
  const canEdit = can(agent, "edit");
  const canDelete = can(agent, "delete");
  const showActivity = enterpriseTier && can(agent, "view_stats");
  const requested = parseAgentPageTab(searchParams.get("tab"));
  // Edit mode covers every tab; the URL keeps it across a reload.
  const editing = canEdit && searchParams.get("edit") === "1";
  const unsaved = useUnsavedChangesGuard({ isDirty: editing && dirty });

  function go(tab: AgentPageTab, edit: boolean): void {
    navigation.go(
      edit
        ? agentEditHref(agent.id, from, tab)
        : agentPageTabHref(agent.id, from, tab),
      { replace: true, scroll: false }
    );
  }

  const owner = mine
    ? skillPage("ownerYou")
    : (placement && isOrganizationSource(placement.source)) ||
        (!agent.owner && !agent.owner_group)
      ? skillPage("ownerOrganization")
      : skillPage("ownerEmail", {
          email: agent.owner?.email ?? agent.owner_group?.name ?? "",
        });

  async function remove(): Promise<void> {
    try {
      await deleteAgent(agent.id);
    } catch (error) {
      toast.error(
        t("editor.toasts.deleteFailed", {
          error:
            error instanceof Error
              ? error.message
              : t("editor.toasts.unknownError"),
        })
      );
      return;
    }
    toast.success(t("editor.toasts.deleted"));
    setDeleting(false);
    await refreshAgents();
    navigation.go(listPath, { replace: true });
  }

  // An agent gives no access: a chat runs without an integration the viewer
  // cannot use.
  const integrations = agent.integrations ?? [];
  const { data: memberIntegrations } = useMemberIntegrations(
    integrations.length > 0
  );
  const unusable = memberIntegrations
    ? integrations
        .filter(
          (link) =>
            !memberIntegrations.some(
              (item) =>
                item.id === link.integration_id &&
                item.access.reason !== "no_access"
            )
        )
        .map((link) => link.integration_name)
    : [];
  const knowledge = knowledgeCount(agent);
  const toolCount = toolsCount(agent, tools);

  /** The tabs, with their views, or their fields in edit mode. In edit mode
   * every tab stays mounted, so its fields keep their state. */
  function tabs(draft: AgentDraft | null): DetailTab<AgentPageTab>[] | null {
    // The switches start from the built-in tools, so the tabs wait for them.
    if (toolsLoading) return null;
    function editable(
      tab: AgentEditableTab,
      label: string,
      view: React.ReactNode,
      fields: React.ReactNode
    ): DetailTab<AgentPageTab> {
      return {
        value: tab,
        label,
        marker: draft?.changed.has(tab) ? editCopy("unsaved") : undefined,
        keepMounted: !!draft,
        content: draft ? (
          <Section gap={2} alignItems="stretch" height="auto">
            {fields}
          </Section>
        ) : (
          view
        ),
      };
    }
    return [
      editable(
        "overview",
        tabCopy("overview"),
        <DetailOverview
          stacked
          description={{ text: agent.description }}
          facts={overviewFacts(
            agent,
            placement ? sourceText(placement.source) : owner,
            unusable
          )}
        />,
        <OverviewFields />
      ),
      editable(
        "instructions",
        tabCopy("instructions"),
        <InstructionsView agent={agent} />,
        <InstructionsFields />
      ),
      editable(
        "knowledge",
        knowledge > 0
          ? tabCopy("knowledgeCount", { count: knowledge })
          : tabCopy("knowledge"),
        <KnowledgeView agent={agent} tools={tools} />,
        <KnowledgeFields agent={agent} />
      ),
      editable(
        "tools",
        toolCount > 0
          ? tabCopy("toolsCount", { count: toolCount })
          : tabCopy("tools"),
        <ToolsView agent={agent} tools={tools} />,
        <ToolsFields tools={tools} />
      ),
      editable(
        "settings",
        tabCopy("settings"),
        <SettingsView
          agent={agent}
          onChanged={async () => {
            await refresh();
          }}
        />,
        <SettingsFields agent={agent} />
      ),
      ...(showActivity
        ? [
            {
              value: "activity" as const,
              label: tabCopy("activity"),
              content: <AgentStats agentId={agent.id} />,
            },
          ]
        : []),
    ];
  }

  /** The header in view mode. */
  const viewHeader: DetailHeader = {
    edit: canEdit
      ? {
          label: headerCopy("edit", { kind: "agent" }),
          onClick: () => go(requested, true),
        }
      : undefined,
    remove: canDelete
      ? {
          label: headerCopy("delete", { kind: "agent" }),
          onClick: () => setDeleting(true),
        }
      : undefined,
    secondary: actions.share
      ? {
          label: t("card.share.tooltip"),
          icon: SvgShare,
          onClick: actions.share,
        }
      : undefined,
    // The admin page manages the agent for the organization, so it has no
    // personal add or disable. A Required agent cannot be turned off; its
    // badge says so.
    primary:
      admin || actions.required
        ? undefined
        : actions.enable
          ? { on: false, onClick: actions.enable, pending: actions.pending }
          : actions.turnOff
            ? { on: true, onClick: actions.turnOff, pending: actions.pending }
            : undefined,
    tryInChat: { onClick: actions.startChat },
    overflow: {
      label: catalogCopy("state.menuLabel", { name: agent.name }),
      items: (admin ? [adminMenu.visibility(agent)] : [actions.pin]).filter(
        (item) => item !== null
      ),
    },
  };

  /** In edit mode the header has only Cancel and Save: the other actions
   * would leave the page, change the agent beside the draft, or delete it. */
  function editHeader(draft: AgentDraft): DetailHeader {
    return {
      secondary: {
        label: editCopy("cancel"),
        onClick: draft.cancel,
        disabled: draft.saving,
      },
      primary: {
        label: editCopy("save"),
        onClick: draft.save,
        pending: draft.saving || draft.uploading,
        tooltip: draft.uploading ? editCopy("uploading") : undefined,
      },
    };
  }

  function panel(draft: AgentDraft | null) {
    return (
      <CustomizePanel
        trail={[crumb]}
        avatar={<HeaderAvatar agent={agent} editable={canEdit} />}
        title={agent.name}
        description={owner}
        // The name and the avatar save at once, also in edit mode: the draft
        // has neither.
        onTitleSave={
          canEdit
            ? async (name) => {
                const trimmed = name.trim();
                if (!trimmed) return t("editor.validation.nameRequired");
                try {
                  await patchAgent(agent.id, { name: trimmed });
                } catch (error) {
                  return error instanceof Error ? error.message : String(error);
                }
                await Promise.all([refresh(), refreshAgents()]);
                return null;
              }
            : undefined
        }
        badge={
          actions.required
            ? { title: catalogCopy("state.required"), color: "info" }
            : undefined
        }
        canLeave={() => !(editing && dirty)}
        loading={false}
        error={false}
        tabs={tabs(draft)}
        tab={requested}
        // A tab change keeps edit mode and the draft.
        onTabChange={(next) => go(next, !!draft)}
        header={draft ? editHeader(draft) : viewHeader}
      >
        <UnsavedChangesModal
          open={unsaved.confirmationOpen}
          onCancel={unsaved.cancelLeave}
          onDiscard={unsaved.discardAndLeave}
        />
        {deleting && (
          <ConfirmationModalLayout
            icon={SvgTrash}
            title={t("editor.deleteModal.title")}
            submit={
              <Button variant="danger" onClick={() => void remove()}>
                {t("editor.delete.button.label")}
              </Button>
            }
            onClose={() => setDeleting(false)}
          >
            <Section alignItems="start" gap={2}>
              <Text as="p" color="text-05">
                {t("editor.deleteModal.body.warning")}
              </Text>
              <Text as="p" color="text-05">
                {t("editor.deleteModal.body.confirm")}
              </Text>
            </Section>
          </ConfirmationModalLayout>
        )}
        {actions.modal}
        {admin && adminMenu.modals}
      </CustomizePanel>
    );
  }

  if (!editing || toolsLoading) return panel(null);
  return (
    <AgentEditor
      agent={agent}
      tools={tools}
      showTab={(tab) => go(tab, true)}
      close={() => {
        if (window.location.pathname === agentPageHref(agent.id, from))
          go(requested, false);
      }}
      confirmLeave={unsaved.requestLeave}
      onDirtyChange={setDirty}
      onSaved={async () => {
        const [reloaded] = await Promise.all([refresh(), refreshAgents()]);
        return reloaded;
      }}
    >
      {panel}
    </AgentEditor>
  );
}

interface CustomizeAgentPageProps {
  agentId: number;
  /** The panel whose agents list the page sits under. */
  from?: AgentPageFrom;
}

/** An agent's page under Customize → Agents or Admin → Agents: a header and
 * tabs, each edited in place, as a skill's page is. */
export default function CustomizeAgentPage({
  agentId,
  from = "customize",
}: CustomizeAgentPageProps) {
  const t = useTranslations("customize.detail");
  const crumb = useListCrumb("agents");
  // An id that is not a number, such as in a typed link, finds no agent.
  const valid = Number.isInteger(agentId);
  const { agent, isLoading, error, refresh } = useAgent(valid ? agentId : null);
  if (agent)
    return (
      <AgentPanel
        agent={agent}
        from={from}
        refresh={async () => {
          // A fetch that fails throws, where a plain revalidation keeps the
          // old agent and reports nothing.
          try {
            await refresh(
              errorHandlingFetcher<FullAgent>(SWR_KEYS.agent(agentId)),
              { revalidate: false }
            );
            return true;
          } catch {
            return false;
          }
        }}
      />
    );
  return (
    <CustomizePanel
      trail={[crumb]}
      title=""
      loading={isLoading}
      error={false}
      notFound={
        error || !valid ? t("notFoundMessage", { kind: "agent" }) : false
      }
    />
  );
}
