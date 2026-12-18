"use client";

import { useTranslations } from "next-intl";
import { Button, Code, LinkButton, Text } from "@opal/components";
import { Section } from "@opal/layouts";
import { SvgBubbleText } from "@opal/icons";
import { useNavigation, useSearchParams } from "@opal/navigation";
import { SEARCH_PARAM_NAMES } from "@/app/app/services/searchParams";
import { useAgent, useAgentStates } from "@/lib/agents/hooks";
import type { FullAgent } from "@/lib/agents/types";
import { checkUserOwnsAgent } from "@/lib/agents/utils";
import { placeItem } from "@/lib/customize/placement";
import { useUser } from "@/providers/UserProvider";
import { DOCS_BASE_URL } from "@/lib/constants";
import { useMemberIntegrations } from "@/lib/integrations/hooks";
import { agentHref } from "@/lib/customize/paths";
import { useAgentActions } from "@/sections/agents/AgentActions";
import CustomizePanel from "@/sections/customize/CustomizePanel";
import { DetailOverview } from "@/sections/customize/CustomizeDetailLayout";
import DetailSection, {
  DetailSectionRow,
} from "@/sections/customize/DetailSection";
import { useListCrumb } from "@/sections/customize/useListCrumb";

function AgentPanel({ agent }: { agent: FullAgent }) {
  const t = useTranslations("agents");
  const tabCopy = useTranslations("customize.skillPage.tabs");
  const catalogCopy = useTranslations("customize.catalog");
  const crumb = useListCrumb("agents");
  const navigation = useNavigation();
  const tab = useSearchParams().get("tab") === "api" ? "api" : "overview";
  const { user } = useUser();
  const { states } = useAgentStates();
  const placement = placeItem({
    kind: "agent",
    agent,
    mine: checkUserOwnsAgent(user, agent),
    state: states.get(agent.id),
  });
  const actions = useAgentActions(agent, placement);
  const required =
    placement?.notes.some((note) => note.kind === "required") ?? false;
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
  const apiExample = `POST /api/chat/send-chat-message\n${JSON.stringify({
    message: "Hello",
    chat_session_info: { persona_id: agent.id },
  })}`;

  return (
    <CustomizePanel
      trail={[crumb]}
      title={agent.name}
      badge={
        required
          ? {
              title: catalogCopy("state.required"),
              color: "info",
            }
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
                {
                  label: t("page.access"),
                  value: agent.is_public
                    ? t("modals.viewer.public.label")
                    : t("page.private"),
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
        {
          value: "api",
          label: t("page.api"),
          content: (
            <DetailSection title={t("page.api")}>
              <Section gap={2} alignItems="start" height="auto">
                <Code>{apiExample}</Code>
                <LinkButton
                  href={`${DOCS_BASE_URL}/developers/guides/chat_new_guide`}
                  target="_blank"
                >
                  {t("modals.viewer.links.apiDocs")}
                </LinkButton>
              </Section>
            </DetailSection>
          ),
        },
      ]}
      tab={tab}
      onTabChange={(next) =>
        navigation.go(
          next === "api"
            ? `${agentHref(agent.id)}?tab=api`
            : agentHref(agent.id),
          { replace: true, scroll: false }
        )
      }
      header={{
        edit: actions.edit
          ? { label: t("card.edit.tooltip"), href: actions.edit }
          : undefined,
        secondary: actions.share
          ? { label: t("card.share.tooltip"), onClick: actions.share }
          : undefined,
        // An agent the user can add offers Enable, as a plugin does; else
        // Chat.
        primary: actions.enable
          ? {
              on: false,
              onClick: actions.enable,
              pending: actions.enablePending,
            }
          : {
              label: t("modals.viewer.links.chat"),
              onClick: actions.startChat,
            },
        overflow: {
          label: catalogCopy("state.menuLabel", { name: agent.name }),
          items: [
            actions.enable ? actions.chat : null,
            actions.pin,
            actions.stats,
            actions.disable,
          ].filter((item) => item !== null),
        },
      }}
    >
      {actions.modal}
    </CustomizePanel>
  );
}

/** An agent's page under Customize → Agents. */
export default function CustomizeAgentPage({ agentId }: { agentId: number }) {
  const t = useTranslations("customize.detail");
  const crumb = useListCrumb("agents");
  const { agent, isLoading, error } = useAgent(agentId);
  if (agent) return <AgentPanel agent={agent} />;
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
