"use client";

import { useFormatter, useTranslations } from "next-intl";
import { LineItemButton, Text } from "@opal/components";
import { SvgBubbleText } from "@opal/icons";
import { Section } from "@opal/layouts";
import { useNavigation } from "@opal/navigation";
import { richNodes } from "@opal/utils";
import { SEARCH_PARAM_NAMES } from "@/app/app/services/searchParams";
import type { FullAgent } from "@/lib/agents/types";
import { useMemberIntegrations } from "@/lib/integrations/hooks";
import {
  useLanguageModels,
  useLanguageModelsForAgent,
} from "@/lib/languageModels/hooks";
import { findDefaultModelDisplayName } from "@/lib/languageModels/options";
import { modelTitle } from "@/lib/languageModels/names";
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
  const links = agent.integrations ?? [];
  const { data: member } = useMemberIntegrations(links.length > 0);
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

/** The Overview tab: the description, who gets the agent, its integrations
 * and its conversation starters, as a skill's facts read. The page header
 * already names who the agent is by. */
export function OverviewView({ agent }: { agent: FullAgent }) {
  const t = useTranslations("agents");
  const skills = useTranslations("skills");
  const policyCopy = useInstallationPolicyCopy();
  const format = useFormatter();
  const navigation = useNavigation();
  const integrations = agent.integrations ?? [];
  // An agent gives no access: a chat runs without an integration the viewer
  // cannot use.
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
  const starters = agent.starter_messages ?? [];
  const result: DetailFact[] = [
    {
      label: skills("adminTable.columns.audience"),
      // The sharing status also counts an owner group.
      value:
        agent.sharing_status === "PUBLIC"
          ? policyCopy.label(agent.installation_policy)
          : agent.sharing_status === "SHARED"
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
  if (integrations.length > 0)
    result.push({
      label: t("editor.integrations.title"),
      value: richNodes(<IntegrationList agent={agent} />),
    });
  if (unusable.length > 0)
    result.push({
      label: t("page.unusable.label"),
      value: t("page.unusable.value", { names: format.list(unusable) }),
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
  result.push({
    label: t("page.agentId"),
    value: String(agent.id),
    mono: true,
    copy: {
      text: String(agent.id),
      label: t("modals.viewer.links.copyAgentId"),
    },
  });
  return (
    <DetailOverview description={{ text: agent.description }} facts={result} />
  );
}

function TextFact({ text }: { text: string }) {
  return (
    <Text
      as="p"
      font="main-ui-body"
      color="text-04"
      // Instructions and reminders keep the paragraphs and lists they were
      // written with.
      wordWrap="whitespace-pre-wrap"
    >
      {text}
    </Text>
  );
}

/** A tab's facts: only what is set, so no row says None or Off. A tab with
 * nothing set says so in one line. */
function TabFacts({
  facts,
}: {
  facts: (DetailFact | false | null | undefined)[];
}) {
  const t = useTranslations("agents.page");
  const shown = facts.filter((fact): fact is DetailFact => Boolean(fact));
  if (shown.length === 0)
    return (
      <Text as="p" font="main-ui-body" color="text-03">
        {t("nothingSet")}
      </Text>
    );
  return <DetailOverview facts={shown} />;
}

export function InstructionsView({ agent }: { agent: FullAgent }) {
  const t = useTranslations("agents");
  return (
    <TabFacts
      facts={[
        !!agent.system_prompt && {
          label: t("editor.prompts.instructions.title"),
          value: richNodes(<TextFact text={agent.system_prompt} />),
        },
        !!agent.task_prompt && {
          label: t("editor.advanced.reminders.title"),
          value: richNodes(<TextFact text={agent.task_prompt} />),
        },
        agent.replace_base_system_prompt && {
          label: t("editor.advanced.overwritePrompt.title"),
          value: t("page.on"),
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
  const knowledge = useTranslations("knowledge.pane");
  const format = useFormatter();
  const values = agentFormValues(agent, tools);
  const list = (label: string, names: string[]) =>
    names.length > 0 && { label, value: format.list(names) };
  return (
    <TabFacts
      facts={[
        values.enable_knowledge && {
          label: knowledge("useKnowledge.title"),
          value: t("page.on"),
        },
        list(
          t("page.knowledge.documentSets"),
          agent.document_sets.map((set) => set.name)
        ),
        list(
          t("page.knowledge.sources"),
          (agent.hierarchy_nodes ?? []).map((node) => node.display_name)
        ),
        list(
          t("page.knowledge.documents"),
          (agent.attached_documents ?? []).map((doc) => doc.title)
        ),
        agent.user_file_ids.length > 0 && {
          label: t("page.knowledge.files"),
          value: t("page.files", { count: agent.user_file_ids.length }),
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
  const on = (shown: boolean, label: string) =>
    shown && { label, value: t("page.on") };
  return (
    <TabFacts
      facts={[
        on(values.image_generation, t("editor.actions.imageGeneration.title")),
        on(values.web_search, t("editor.actions.webSearch.title")),
        on(values.open_url, t("editor.actions.openUrl.title")),
        (agent.integrations ?? []).length > 0 && {
          label: t("editor.integrations.title"),
          value: richNodes(<IntegrationList agent={agent} />),
        },
      ]}
    />
  );
}

export function SettingsView({ agent }: { agent: FullAgent }) {
  const t = useTranslations("agents");
  const modelCopy = useTranslations("common.modelSelectors");
  const format = useFormatter();
  const { appName } = useSettings();
  const { llmProviders, isLoading: modelsLoading } = useLanguageModelsForAgent(
    agent.id
  );
  // The workspace default, named as the editor's Global Default row names
  // it; only the unscoped list is sure to carry it.
  const { llmProviders: globalProviders, defaultText } = useLanguageModels();
  const globalDefaultName = findDefaultModelDisplayName(
    globalProviders,
    defaultText
  );
  // The request ended without providers: it failed.
  const modelsFailed = !modelsLoading && llmProviders === undefined;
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
  // The agent carries its labels' names, so the row needs no catalog.
  const labelNames = (agent.labels ?? []).map((label) => label.name);
  return (
    <TabFacts
      facts={[
        {
          label: t("modals.viewer.defaultModel.title"),
          value:
            agent.default_model_configuration_id === null ||
            agent.default_model_configuration_id === undefined
              ? globalDefaultName
                ? t("page.settings.globalDefaultModel", {
                    model: globalDefaultName,
                  })
                : modelCopy("globalDefault.label")
              : model
                ? modelTitle(model)
                : modelsFailed
                  ? t("page.settings.modelLoadFailed")
                  : modelsLoading
                    ? t("page.settings.modelLoading")
                    : t("page.settings.modelUnavailable"),
        },
        !!agent.search_start_date && {
          label: t("modals.viewer.knowledgeCutoff.title"),
          value: format.dateTime(new Date(agent.search_start_date), {
            dateStyle: "medium",
          }),
        },
        agent.allow_delegation && {
          label: t("editor.advanced.allowDelegation.title", { appName }),
          value: t("page.on"),
        },
        labelNames.length > 0 && {
          label: t("page.settings.labels"),
          value: format.list(labelNames),
        },
        overrides > 0 && {
          label: t("editor.argumentOverrides.title"),
          value: t("page.settings.overrides", { count: overrides }),
        },
      ]}
    />
  );
}
