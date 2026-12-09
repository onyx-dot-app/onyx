import type { useTranslations } from "next-intl";
import type { NewAgentDraft } from "@/lib/agents/newAgentDraft";
import type { UseCase } from "@/lib/playground-onboarding/types";

interface TemplateEntry {
  id: string;
  /** A key of the editor's avatar icons. */
  icon: string;
}

/** The three templates offered for each use case, in picker order. Their
 * texts are in the catalog under `onboarding.playground.guidedAgent.templates`. */
const TEMPLATES = {
  hr: [
    { id: "hrHelper", icon: "BooksLine" },
    { id: "newHireGuide", icon: "Info" },
    { id: "policyChecker", icon: "Check" },
  ],
  engineering: [
    { id: "engineeringHelper", icon: "Terminal" },
    { id: "incidentHelper", icon: "Activity" },
    { id: "codeExplainer", icon: "TextLines" },
  ],
  support: [
    { id: "supportHelper", icon: "QuestionMark" },
    { id: "replyDrafter", icon: "Pen" },
    { id: "ticketTriage", icon: "Hash" },
  ],
  sales: [
    { id: "dealAssistant", icon: "BarChart" },
    { id: "objectionHelper", icon: "BooksStack" },
    { id: "followUpWriter", icon: "Pen" },
  ],
  other: [
    { id: "knowledgeAssistant", icon: "Search" },
    { id: "documentSummariser", icon: "File" },
    { id: "documentFinder", icon: "BooksStack" },
  ],
} as const satisfies Record<UseCase, readonly TemplateEntry[]>;

export type GuidedAgentTemplateId = (typeof TEMPLATES)[UseCase][number]["id"];

export type GuidedAgentTranslate = ReturnType<
  typeof useTranslations<"onboarding.playground.guidedAgent">
>;

/** A template's texts and avatar, named as the agent editor's form values. */
export interface GuidedAgentTemplate {
  id: GuidedAgentTemplateId;
  name: string;
  description: string;
  instructions: string;
  starter_messages: string[];
  icon_name: string;
}

/** The use case the templates follow. A workspace with no answer gets the
 * general set. */
export function guidedAgentUseCase(
  useCase: UseCase | null | undefined
): UseCase {
  return useCase ?? "other";
}

export function guidedAgentTemplates(
  useCase: UseCase,
  t: GuidedAgentTranslate
): GuidedAgentTemplate[] {
  return TEMPLATES[useCase].map(({ id, icon }) => ({
    id,
    name: t(`templates.${id}.name`),
    description: t(`templates.${id}.description`),
    instructions: t(`templates.${id}.instructions`),
    starter_messages: [
      t(`templates.${id}.starter1`),
      t(`templates.${id}.starter2`),
      t(`templates.${id}.starter3`),
    ],
    icon_name: icon,
  }));
}

/** The new agent is shared with the whole workspace, and answers from the
 * knowledge the creator adds in the editor. */
export function guidedAgentDraft(template: GuidedAgentTemplate): NewAgentDraft {
  return {
    name: template.name,
    description: template.description,
    instructions: template.instructions,
    starter_messages: template.starter_messages,
    icon_name: template.icon_name,
    enable_knowledge: true,
    is_public: true,
  };
}

/** The agent editor's query parameter naming the template it was filled from. */
export const GUIDED_AGENT_PARAM = "guided";
/** Set on the way back from making a document set for the agent. */
export const GUIDED_AGENT_BACK_PARAM = "back";
export const GUIDED_AGENT_BACK_FROM_SET = "set";

/** The agent editor, filled from `templateId` through the new-agent draft. */
export function guidedAgentEditorHref(
  templateId: GuidedAgentTemplateId
): `/app/agents/create?${string}` {
  return `/app/agents/create?${GUIDED_AGENT_PARAM}=${templateId}`;
}

/** The editor again after making a document set; its draft is kept. */
export function guidedAgentEditorReturnHref(
  templateId: GuidedAgentTemplateId
): `/app/agents/create?${string}` {
  return `${guidedAgentEditorHref(templateId)}&${GUIDED_AGENT_BACK_PARAM}=${GUIDED_AGENT_BACK_FROM_SET}`;
}
