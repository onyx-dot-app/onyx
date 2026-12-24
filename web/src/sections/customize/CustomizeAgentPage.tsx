"use client";

import { useTranslations } from "next-intl";
import { useSWRConfig } from "swr";
import { Button, Text } from "@opal/components";
import { toast } from "@opal/layouts";
import { SvgBubbleText, SvgShare } from "@opal/icons";
import { useNavigation, useSearchParams } from "@opal/navigation";
import { SEARCH_PARAM_NAMES } from "@/app/app/services/searchParams";
import { useAgent, useAgentStates } from "@/lib/agents/hooks";
import {
  updateAgentAvatar,
  uploadFile,
  type AgentAvatarChange,
} from "@/lib/agents/svc";
import type { FullAgent } from "@/lib/agents/types";
import { checkUserOwnsAgent } from "@/lib/agents/utils";
import {
  agentPageTabHref,
  parseAgentPageTab,
  type AgentPageTab,
} from "@/lib/customize/paths";
import { placeItem } from "@/lib/customize/placement";
import { can } from "@/lib/permissions/resource-actions";
import { useTierAtLeast } from "@/lib/tiers/hooks";
import { Tier } from "@/lib/tiers/types";
import { useUser } from "@/providers/UserProvider";
import { useMemberIntegrations } from "@/lib/integrations/hooks";
import { SWR_KEYS } from "@/lib/swr-keys";
import AgentAvatar from "@/refresh-components/avatars/AgentAvatar";
import { useAgentActions } from "@/sections/agents/AgentActions";
import AgentAvatarPicker from "@/sections/agents/AgentAvatarPicker";
import AgentStats from "@/sections/agents/AgentStats";
import { useAgentBulkActions } from "@/sections/agents/useAgentBulkActions";
import { useAdminAgentMenu } from "@/sections/agents/useAdminAgentMenu";
import CustomizePanel from "@/sections/customize/CustomizePanel";
import { DetailOverview } from "@/sections/customize/CustomizeDetailLayout";
import DetailSection, {
  DetailSectionRow,
} from "@/sections/customize/DetailSection";
import { useListCrumb } from "@/sections/customize/useListCrumb";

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
}: {
  agent: FullAgent;
  from: AgentPageFrom;
}) {
  const t = useTranslations("agents");
  const tabCopy = useTranslations("customize.skillPage.tabs");
  const catalogCopy = useTranslations("customize.catalog");
  const skillsCopy = useTranslations("skills");
  const crumb = useListCrumb("agents");
  const navigation = useNavigation();
  const searchParams = useSearchParams();
  const enterpriseTier = useTierAtLeast(Tier.ENTERPRISE);
  const { user } = useUser();
  const { stateOf, guest } = useAgentStates();
  const placement = placeItem({
    kind: "agent",
    agent,
    mine: checkUserOwnsAgent(user, agent),
    state: stateOf(agent.id),
    guest,
  });
  const actions = useAgentActions(agent, placement);
  const admin = from === "admin";
  const bulk = useAgentBulkActions({
    items: [agent],
    onDeleted: () => navigation.go("/admin/agents", { replace: true }),
  });
  const adminMenu = useAdminAgentMenu({
    onOpen: () => undefined,
    onDelete: () => bulk.confirmDelete([agent]),
  });
  const chatHref = `/app?${SEARCH_PARAM_NAMES.AGENT_ID}=${agent.id}` as const;
  const origin = typeof window === "undefined" ? "" : window.location.origin;
  const none = t("page.none");
  const integrations = agent.integrations ?? [];
  // An agent gives no access: a chat runs without an integration the viewer
  // cannot use.
  const { data: memberIntegrations } = useMemberIntegrations(
    integrations.length > 0
  );
  const usableIds = new Set(
    (memberIntegrations ?? [])
      .filter((integration) => integration.access.reason !== "no_access")
      .map((integration) => integration.id)
  );
  const unusable = memberIntegrations
    ? integrations.filter((item) => !usableIds.has(item.integration_id))
    : [];
  const list = (names: string[]) => (names.length ? names.join(", ") : none);
  const starters = agent.starter_messages ?? [];
  const showActivity = enterpriseTier && can(agent, "view_stats");
  function showTab(next: AgentPageTab): void {
    navigation.go(agentPageTabHref(agent.id, from, next), {
      replace: true,
      scroll: false,
    });
  }

  return (
    <CustomizePanel
      trail={[crumb]}
      avatar={<HeaderAvatar agent={agent} editable={!!actions.edit} />}
      title={agent.name}
      badge={
        actions.required
          ? { title: catalogCopy("state.required"), color: "info" }
          : undefined
      }
      loading={false}
      error={false}
      tabs={[
        {
          value: "overview",
          label: tabCopy("overview"),
          content: (
            <DetailOverview
              description={{ text: agent.description }}
              facts={[
                {
                  label: t("page.owner"),
                  value:
                    agent.owner?.email ?? agent.owner_group?.name ?? "Onyx",
                },
                // In the words of a skill's page.
                {
                  label: skillsCopy("adminTable.columns.audience"),
                  value: agent.is_public
                    ? skillsCopy(
                        `installationPolicy.${agent.installation_policy}.label`
                      )
                    : agent.users.length > 0 || agent.groups.length > 0
                      ? skillsCopy("adminTable.shared")
                      : skillsCopy("adminTable.private"),
                },
                {
                  label: t("modals.viewer.knowledge.title"),
                  value: list([
                    ...agent.document_sets.map((set) => set.name),
                    ...(agent.hierarchy_nodes ?? []).map(
                      (node) => node.display_name
                    ),
                    ...(agent.attached_documents ?? []).map((doc) => doc.title),
                    ...(agent.user_file_ids.length
                      ? [t("page.files", { count: agent.user_file_ids.length })]
                      : []),
                  ]),
                },
                {
                  label: t("modals.viewer.actions.title"),
                  value: list(
                    integrations.map((item) => item.integration_name)
                  ),
                },
                unusable.length > 0 && {
                  label: t("page.unusable.label"),
                  value: t("page.unusable.value", {
                    names: unusable
                      .map((item) => item.integration_name)
                      .join(", "),
                  }),
                },
                {
                  label: t("page.agentId"),
                  value: String(agent.id),
                  mono: true,
                  copy: {
                    text: String(agent.id),
                    label: t("modals.viewer.links.copyAgentId"),
                  },
                },
                {
                  label: t("page.link"),
                  value: chatHref,
                  mono: true,
                  oneLine: true,
                  copy: {
                    text: `${origin}${chatHref}`,
                    label: t("modals.viewer.links.copyLink"),
                  },
                },
              ]}
            >
              {(agent.system_prompt || starters.length > 0) && (
                <DetailSection title={t("modals.viewer.instructions.title")}>
                  {agent.system_prompt && (
                    <DetailSectionRow
                      label={t("modals.viewer.instructions.title")}
                    >
                      <Text as="p" font="main-ui-body" color="text-04">
                        {agent.system_prompt}
                      </Text>
                    </DetailSectionRow>
                  )}
                  {starters.length > 0 && (
                    <DetailSectionRow
                      label={t("modals.viewer.conversationStarters.title")}
                    >
                      {starters.map((starter, index) => (
                        <Button
                          key={index}
                          size="sm"
                          prominence="tertiary"
                          icon={SvgBubbleText}
                          {...navigation.linkTo(
                            `/app?${new URLSearchParams({
                              [SEARCH_PARAM_NAMES.AGENT_ID]: String(agent.id),
                              [SEARCH_PARAM_NAMES.USER_PROMPT]: starter.message,
                              [SEARCH_PARAM_NAMES.SEND_ON_LOAD]: "true",
                            })}`
                          )}
                        >
                          {starter.message}
                        </Button>
                      ))}
                    </DetailSectionRow>
                  )}
                </DetailSection>
              )}
            </DetailOverview>
          ),
        },
        ...(showActivity
          ? [
              {
                value: "activity" as const,
                label: t("page.tabs.activity"),
                content: <AgentStats agentId={agent.id} />,
              },
            ]
          : []),
      ]}
      tab={parseAgentPageTab(searchParams.get("tab"))}
      onTabChange={showTab}
      header={{
        edit: actions.edit
          ? {
              label: t("card.edit.tooltip"),
              href: actions.edit,
            }
          : undefined,
        secondary: actions.share
          ? {
              label: t("card.share.tooltip"),
              icon: SvgShare,
              onClick: actions.share,
            }
          : undefined,
        // The admin page manages the agent for the organization, so it has
        // no personal add, pin or disable.
        primary:
          actions.enable && !admin
            ? { on: false, onClick: actions.enable, pending: actions.pending }
            : {
                label: t("modals.viewer.links.chat"),
                onClick: actions.startChat,
              },
        overflow: {
          label: catalogCopy("state.menuLabel", { name: agent.name }),
          items: (admin
            ? [adminMenu.visibility(agent), adminMenu.remove(agent)]
            : [
                actions.enable ? actions.chat : null,
                actions.pin,
                actions.disable,
              ]
          ).filter((item) => item !== null),
        },
      }}
    >
      {actions.modal}
      {admin && bulk.failures}
      {admin && bulk.modals}
      {admin && adminMenu.modals}
    </CustomizePanel>
  );
}

interface CustomizeAgentPageProps {
  agentId: number;
  /** The panel whose agents list the page sits under. */
  from?: AgentPageFrom;
}

/** An agent's page under Customize → Agents or Admin → Agents. */
export default function CustomizeAgentPage({
  agentId,
  from = "customize",
}: CustomizeAgentPageProps) {
  const t = useTranslations("customize.detail");
  const crumb = useListCrumb("agents");
  const { agent, isLoading, error } = useAgent(agentId);
  if (agent) return <AgentPanel agent={agent} from={from} />;
  return (
    <CustomizePanel
      trail={[crumb]}
      title=""
      loading={isLoading}
      error={false}
      notFound={error ? t("notFoundMessage", { kind: "agent" }) : false}
    />
  );
}
