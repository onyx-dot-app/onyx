"use client";

import { useState } from "react";
import { useFormatter, useTranslations } from "next-intl";
import { Button, LineItemButton, Text } from "@opal/components";
import { SvgBubbleText, SvgEye, SvgEyeOff } from "@opal/icons";
import { Section, toast } from "@opal/layouts";
import { useNavigation } from "@opal/navigation";
import { richNodes } from "@opal/utils";
import { SEARCH_PARAM_NAMES } from "@/app/app/services/searchParams";
import { useAgentLabels, useRefreshAgentLists } from "@/lib/agents/hooks";
import { toggleAgentListed } from "@/lib/agents/svc";
import type { FullAgent } from "@/lib/agents/types";
import { useMemberIntegrations } from "@/lib/integrations/hooks";
import { useLanguageModelsForAgent } from "@/lib/languageModels/hooks";
import { modelTitle } from "@/lib/languageModels/names";
import { can } from "@/lib/permissions/resource-actions";
import { useSettings } from "@/lib/settings/hooks";
import { useInstallationPolicyCopy } from "@/lib/skills/hooks";
import type { BuiltInTools } from "@/sections/agents/editor/agentForm";
import { agentFormValues } from "@/sections/agents/editor/agentForm";
import {
  DetailOverview,
  type DetailFact,
} from "@/sections/customize/CustomizeDetailLayout";
import { integrationLogo } from "@/sections/integrations/integrationLogo";

/** The agent's integrations, each with its logo where the viewer can see
 * the integration. */
function IntegrationList({ agent }: { agent: FullAgent }) {
  const t = useTranslations("agents.page");
  const links = agent.integrations ?? [];
  const { data: member } = useMemberIntegrations(links.length > 0);
  if (links.length === 0)
    return (
      <Text as="p" font="main-ui-body" color="text-03">
        {t("none")}
      </Text>
    );
  return (
    <Section
      flexDirection="row"
      gap={1}
      wrap
      height="auto"
      justifyContent="start"
    >
      {links.map((link) => {
        const integration = member?.find(
          (item) => item.id === link.integration_id
        );
        const Logo = integration ? integrationLogo(integration) : null;
        return (
          <Section
            key={link.integration_id}
            flexDirection="row"
            gap={0.5}
            width="auto"
            height="auto"
            alignItems="center"
          >
            {Logo && <Logo size={16} />}
            <Text font="main-ui-body" color="text-04">
              {link.integration_name}
            </Text>
          </Section>
        );
      })}
    </Section>
  );
}

/** The Overview facts: where the agent comes from, who gets it, its
 * integrations and its conversation starters, as a skill's facts read. */
export function useAgentOverviewFacts() {
  const t = useTranslations("agents");
  const skills = useTranslations("skills");
  const sourceCopy = useTranslations("customize.detail.source");
  const policyCopy = useInstallationPolicyCopy();
  const format = useFormatter();
  const navigation = useNavigation();

  /** `unusable`: the agent's integrations that the viewer cannot use; a
   * chat with the agent runs without them. */
  return function facts(
    agent: FullAgent,
    source: string,
    unusable: string[]
  ): DetailFact[] {
    const shared = agent.users.length > 0 || agent.groups.length > 0;
    const starters = agent.starter_messages ?? [];
    const result: DetailFact[] = [
      { label: sourceCopy("label"), value: source },
      {
        label: skills("adminTable.columns.audience"),
        value: agent.is_public
          ? policyCopy.label(agent.installation_policy)
          : shared
            ? skills("adminTable.shared")
            : skills("adminTable.private"),
      },
    ];
    if (agent.group_shares.length > 0)
      result.push({
        label: skills("groups.title"),
        value: format.list(
          agent.group_shares.map((share) =>
            share.installation_policy === null ||
            share.installation_policy === undefined
              ? share.group_name
              : skills("groups.entry", {
                  name: share.group_name,
                  policy: policyCopy.label(share.installation_policy),
                })
          )
        ),
      });
    result.push({
      label: t("modals.viewer.actions.title"),
      value: richNodes(<IntegrationList agent={agent} />),
    });
    if (unusable.length > 0)
      result.push({
        label: t("page.unusable.label"),
        value: t("page.unusable.value", { names: unusable.join(", ") }),
      });
    if (starters.length > 0)
      result.push({
        label: t("modals.viewer.conversationStarters.title"),
        value: richNodes(
          <Section gap={0.25} alignItems="stretch" height="auto">
            {starters.map((starter, index) => (
              // A row, not a button: a long starter wraps in the card.
              <LineItemButton
                key={index}
                icon={SvgBubbleText}
                title={starter.message}
                font="main-ui-body"
                padding={0}
                {...navigation.linkTo(
                  `/app?${new URLSearchParams({
                    [SEARCH_PARAM_NAMES.AGENT_ID]: String(agent.id),
                    [SEARCH_PARAM_NAMES.USER_PROMPT]: starter.message,
                    [SEARCH_PARAM_NAMES.SEND_ON_LOAD]: "true",
                  })}`
                )}
              />
            ))}
          </Section>
        ),
      });
    const chatHref = `/app?${SEARCH_PARAM_NAMES.AGENT_ID}=${agent.id}`;
    const origin = typeof window === "undefined" ? "" : window.location.origin;
    result.push({
      label: t("page.agentId"),
      value: String(agent.id),
      mono: true,
      copy: {
        text: String(agent.id),
        label: t("modals.viewer.links.copyAgentId"),
      },
    });
    result.push({
      label: t("page.link"),
      value: chatHref,
      mono: true,
      oneLine: true,
      copy: {
        text: `${origin}${chatHref}`,
        label: t("modals.viewer.links.copyLink"),
      },
    });
    return result;
  };
}

function TextFact({ text }: { text: string }) {
  const t = useTranslations("agents.page");
  return (
    <Text as="p" font="main-ui-body" color={text ? "text-04" : "text-03"}>
      {text || t("none")}
    </Text>
  );
}

export function InstructionsView({ agent }: { agent: FullAgent }) {
  const t = useTranslations("agents");
  return (
    <DetailOverview
      facts={[
        {
          label: t("editor.prompts.instructions.title"),
          value: richNodes(<TextFact text={agent.system_prompt ?? ""} />),
        },
        {
          label: t("editor.advanced.reminders.title"),
          value: richNodes(<TextFact text={agent.task_prompt ?? ""} />),
        },
        {
          label: t("editor.advanced.overwritePrompt.title"),
          value: agent.replace_base_system_prompt
            ? t("page.on")
            : t("page.off"),
        },
      ]}
    />
  );
}

/** The number of knowledge items of the agent, for the tab's label. */
export function knowledgeCount(agent: FullAgent): number {
  return (
    agent.document_sets.length +
    (agent.hierarchy_nodes ?? []).length +
    (agent.attached_documents ?? []).length +
    agent.user_file_ids.length
  );
}

export function KnowledgeView({
  agent,
  tools,
}: {
  agent: FullAgent;
  tools: BuiltInTools;
}) {
  const t = useTranslations("agents");
  const values = agentFormValues(agent, tools);
  const list = (names: string[]) =>
    names.length ? names.join(", ") : t("page.none");
  return (
    <DetailOverview
      facts={[
        {
          label: t("page.knowledge.search"),
          value: values.enable_knowledge ? t("page.on") : t("page.off"),
        },
        {
          label: t("page.knowledge.documentSets"),
          value: list(agent.document_sets.map((set) => set.name)),
        },
        {
          label: t("page.knowledge.sources"),
          value: list(
            (agent.hierarchy_nodes ?? []).map((node) => node.display_name)
          ),
        },
        {
          label: t("page.knowledge.documents"),
          value: list((agent.attached_documents ?? []).map((doc) => doc.title)),
        },
        {
          label: t("page.knowledge.files"),
          value: agent.user_file_ids.length
            ? t("page.files", { count: agent.user_file_ids.length })
            : t("page.none"),
        },
      ]}
    />
  );
}

/** The number of tools of the agent, for the tab's label: its built-in
 * actions and its integrations. */
export function toolsCount(agent: FullAgent, tools: BuiltInTools): number {
  const values = agentFormValues(agent, tools);
  return (
    [values.image_generation, values.web_search, values.open_url].filter(
      Boolean
    ).length + (agent.integrations ?? []).length
  );
}

export function ToolsView({
  agent,
  tools,
}: {
  agent: FullAgent;
  tools: BuiltInTools;
}) {
  const t = useTranslations("agents");
  const values = agentFormValues(agent, tools);
  const onOff = (on: boolean) => (on ? t("page.on") : t("page.off"));
  return (
    <DetailOverview
      facts={[
        {
          label: t("editor.actions.imageGeneration.title"),
          value: onOff(values.image_generation),
        },
        {
          label: t("editor.actions.webSearch.title"),
          value: onOff(values.web_search),
        },
        {
          label: t("editor.actions.openUrl.title"),
          value: onOff(values.open_url),
        },
        {
          label: t("modals.viewer.actions.title"),
          value: richNodes(<IntegrationList agent={agent} />),
        },
      ]}
    />
  );
}

/** Unlist the agent, or list it again. Delete is the header's trash. */
function ListingControl({
  agent,
  onChanged,
}: {
  agent: FullAgent;
  onChanged: () => Promise<void>;
}) {
  const t = useTranslations("agents");
  const refreshAgents = useRefreshAgentLists();
  const [busy, setBusy] = useState(false);
  if (!can(agent, "list")) return null;

  async function toggleListed() {
    setBusy(true);
    try {
      await toggleAgentListed(agent.id, agent.is_listed);
      await Promise.all([onChanged(), refreshAgents()]);
    } catch (error) {
      toast.error(
        error instanceof Error
          ? error.message
          : t("editor.toasts.toggleListedFailed")
      );
    } finally {
      setBusy(false);
    }
  }

  const listCopy = agent.is_listed ? "unlist" : "relist";
  return (
    <DetailOverview
      facts={[
        {
          label: t(`editor.visibility.${listCopy}.title`),
          value: richNodes(
            <Section gap={0.5} alignItems="start" height="auto">
              <Text as="p" font="secondary-body" color="text-03">
                {t(`editor.visibility.${listCopy}.description`)}
              </Text>
              <Button
                prominence="secondary"
                size="sm"
                icon={agent.is_listed ? SvgEyeOff : SvgEye}
                disabled={busy}
                onClick={() => void toggleListed()}
              >
                {t(`editor.visibility.${listCopy}.button.label`)}
              </Button>
            </Section>
          ),
        },
      ]}
    />
  );
}

export function SettingsView({
  agent,
  onChanged,
}: {
  agent: FullAgent;
  onChanged: () => Promise<void>;
}) {
  const t = useTranslations("agents");
  const format = useFormatter();
  const { appName } = useSettings();
  const { llmProviders, isLoading: modelsLoading } = useLanguageModelsForAgent(
    agent.id
  );
  // The request ended without providers: it failed.
  const modelsFailed = !modelsLoading && llmProviders === undefined;
  const { labels } = useAgentLabels();
  const model = (llmProviders ?? [])
    .flatMap((provider) => provider.model_configurations)
    .find((config) => config.id === agent.default_model_configuration_id);
  const overrides = (agent.integrations ?? []).reduce(
    (count, link) =>
      count +
      Object.values(link.action_settings.argument_overrides ?? {}).reduce(
        (sum, byArgument) => sum + Object.keys(byArgument ?? {}).length,
        0
      ),
    0
  );
  const labelNames = (labels ?? [])
    .filter((label) => agent.labels?.some((own) => own.id === label.id))
    .map((label) => label.name);
  return (
    <Section gap={2} alignItems="stretch" height="auto">
      <DetailOverview
        facts={[
          {
            label: t("modals.viewer.defaultModel.title"),
            value:
              agent.default_model_configuration_id === null ||
              agent.default_model_configuration_id === undefined
                ? t("page.settings.globalDefault")
                : model
                  ? modelTitle(model)
                  : modelsFailed
                    ? t("page.settings.modelLoadFailed")
                    : modelsLoading
                      ? t("page.settings.modelLoading")
                      : t("page.settings.modelUnavailable"),
          },
          {
            label: t("modals.viewer.knowledgeCutoff.title"),
            value: agent.search_start_date
              ? format.dateTime(new Date(agent.search_start_date), {
                  dateStyle: "medium",
                })
              : t("page.none"),
          },
          {
            label: t("editor.advanced.allowDelegation.title", { appName }),
            value: agent.allow_delegation ? t("page.on") : t("page.off"),
          },
          {
            label: t("page.settings.labels"),
            value: labelNames.length ? labelNames.join(", ") : t("page.none"),
          },
          {
            label: t("editor.argumentOverrides.title"),
            value: overrides
              ? t("page.settings.overrides", { count: overrides })
              : t("page.none"),
          },
        ]}
      />
      <ListingControl agent={agent} onChanged={onChanged} />
    </Section>
  );
}
