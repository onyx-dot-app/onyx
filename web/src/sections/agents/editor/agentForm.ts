import type { PersonaPatchRequest } from "@onyx-ai/shared/api";
import { useTranslations } from "next-intl";
import * as Yup from "yup";
import type { ValidSources } from "@/lib/connectors/types/source";
import {
  MAX_CHARACTERS_AGENT_DESCRIPTION,
  MAX_CHARACTERS_STARTER_MESSAGE,
} from "@/lib/constants";
import { isDateInFuture } from "@/lib/dateUtils";
import {
  draftFromLink,
  hasArgumentOverrideErrors,
  toIntegrationInput,
  type AgentIntegrationDraft,
} from "@/lib/agents/integrations";
import type { AgentUpsertParameters, FullAgent } from "@/lib/agents/types";
import type { AgentEditableTab } from "@/lib/customize/paths";
import {
  IMAGE_GENERATION_TOOL_ID,
  OPEN_URL_TOOL_ID,
  SEARCH_TOOL_ID,
  WEB_SEARCH_TOOL_ID,
} from "@/lib/tools/constants";
import { useAvailableTools } from "@/lib/tools/hooks";

/** The number of conversation starter fields. */
export const STARTER_MESSAGES_COUNT = 4;

type AvailableTool = ReturnType<typeof useAvailableTools>["tools"][number];

/** The built-in tools that the agent's switches turn on and off. */
export interface BuiltInTools {
  search?: AvailableTool;
  imageGeneration?: AvailableTool;
  webSearch?: AvailableTool;
  openUrl?: AvailableTool;
}

export function useBuiltInTools() {
  const { tools, isLoading } = useAvailableTools();
  const find = (id: string) =>
    tools.find((tool) => tool.in_code_tool_id === id);
  const builtIn: BuiltInTools = {
    search: find(SEARCH_TOOL_ID),
    imageGeneration: find(IMAGE_GENERATION_TOOL_ID),
    webSearch: find(WEB_SEARCH_TOOL_ID),
    openUrl: find(OPEN_URL_TOOL_ID),
  };
  return { tools: builtIn, isLoading };
}

function hasTool(agent: FullAgent | undefined, id: string): boolean {
  return agent?.tools?.some((tool) => tool.in_code_tool_id === id) ?? false;
}

/** The agent's built-in tools that no switch shows: an unavailable tool, or
 * one without a switch. A save keeps them. */
function keptTools(agent: FullAgent | undefined, tools: BuiltInTools) {
  const switched = new Set(
    [tools.search, tools.imageGeneration, tools.webSearch, tools.openUrl].map(
      (tool) => tool?.id
    )
  );
  return (agent?.tools ?? []).flatMap((tool) =>
    tool.in_code_tool_id && !switched.has(tool.id)
      ? [{ id: tool.id, in_code_tool_id: tool.in_code_tool_id }]
      : []
  );
}

/** The form values of an agent; a new agent when `agent` is undefined. */
export function agentFormValues(
  agent: FullAgent | undefined,
  tools: BuiltInTools
) {
  return {
    name: agent?.name ?? "",
    description: agent?.description ?? "",
    instructions: agent?.system_prompt ?? "",
    starter_messages: Array.from(
      { length: STARTER_MESSAGES_COUNT },
      (_, i) => agent?.starter_messages?.[i]?.message ?? ""
    ),
    enable_knowledge:
      hasTool(agent, SEARCH_TOOL_ID) ||
      (agent?.document_sets?.length ?? 0) > 0 ||
      (agent?.hierarchy_nodes?.length ?? 0) > 0 ||
      (agent?.attached_documents?.length ?? 0) > 0 ||
      (agent?.user_file_ids?.length ?? 0) > 0,
    document_set_ids: agent?.document_sets?.map((set) => set.id) ?? [],
    document_ids: agent?.attached_documents?.map((doc) => doc.id) ?? [],
    hierarchy_node_ids: agent?.hierarchy_nodes?.map((node) => node.id) ?? [],
    user_file_ids: agent?.user_file_ids ?? [],
    selected_sources: new Array<ValidSources>(),
    default_model_configuration_id:
      agent?.default_model_configuration_id ?? null,
    knowledge_cutoff_date: agent?.search_start_date
      ? new Date(agent.search_start_date)
      : null,
    replace_base_system_prompt: agent?.replace_base_system_prompt ?? false,
    allow_delegation: agent?.allow_delegation ?? false,
    reminders: agent?.task_prompt ?? "",
    // A tool that is not configured stays off, so a save never names a
    // tool that is not available.
    image_generation:
      !!tools.imageGeneration && hasTool(agent, IMAGE_GENERATION_TOOL_ID),
    web_search: !!tools.webSearch && hasTool(agent, WEB_SEARCH_TOOL_ID),
    open_url: !!tools.openUrl && hasTool(agent, OPEN_URL_TOOL_ID),
    integrations: (agent?.integrations ?? []).map(draftFromLink),
    label_ids: agent?.labels?.map((label) => label.id) ?? [],
    kept_tools: keptTools(agent, tools),
  };
}

export type AgentFormValues = ReturnType<typeof agentFormValues>;

/** The fields that each form shows and saves. */
const FORM_FIELDS = {
  create: ["name", "description", "instructions"],
  overview: ["description", "starter_messages"],
  instructions: ["instructions", "reminders", "replace_base_system_prompt"],
  knowledge: [
    "enable_knowledge",
    "document_set_ids",
    "document_ids",
    "hierarchy_node_ids",
    "user_file_ids",
    "selected_sources",
  ],
  tools: ["integrations"],
  settings: [
    "default_model_configuration_id",
    "knowledge_cutoff_date",
    "integrations",
  ],
} as const satisfies Record<
  AgentEditableTab | "create",
  readonly (keyof AgentFormValues)[]
>;

/** The validation of one form: only the fields that it shows, so a stored
 * value that the form cannot change never blocks its save. */
export function useAgentFormSchema(form: AgentEditableTab | "create") {
  const t = useTranslations("agents");
  return Yup.object({
    name: Yup.string().required(t("editor.validation.nameRequired")),
    description: Yup.string()
      .max(
        MAX_CHARACTERS_AGENT_DESCRIPTION,
        t("editor.validation.descriptionMax", {
          max: MAX_CHARACTERS_AGENT_DESCRIPTION,
        })
      )
      .optional(),
    instructions: Yup.string().optional(),
    starter_messages: Yup.array().of(
      Yup.string().max(
        MAX_CHARACTERS_STARTER_MESSAGE,
        t("editor.validation.starterMax", {
          max: MAX_CHARACTERS_STARTER_MESSAGE,
        })
      )
    ),
    enable_knowledge: Yup.boolean(),
    document_set_ids: Yup.array().of(Yup.number()),
    document_ids: Yup.array().of(Yup.string()),
    hierarchy_node_ids: Yup.array().of(Yup.number()),
    user_file_ids: Yup.array().of(Yup.string()),
    selected_sources: Yup.array().of(Yup.string()),
    default_model_configuration_id: Yup.number().nullable().optional(),
    knowledge_cutoff_date: Yup.date()
      .nullable()
      .optional()
      .test(
        "knowledge-cutoff-date-not-in-future",
        t("editor.validation.cutoffInFuture"),
        (value) => !value || !isDateInFuture(value)
      ),
    replace_base_system_prompt: Yup.boolean(),
    reminders: Yup.string().optional(),
    integrations: Yup.mixed<AgentIntegrationDraft[]>().test(
      "argument-overrides-valid",
      t("editor.argumentOverrides.invalid"),
      (drafts) => !drafts || !hasArgumentOverrideErrors(drafts)
    ),
  }).pick(FORM_FIELDS[form]);
}

/** The filled conversation starters, or null for none. */
export function starterMessagesOf(values: AgentFormValues) {
  const starters = values.starter_messages
    .filter((message) => message.trim() !== "")
    .map((message) => ({ message, name: message }));
  return starters.length > 0 ? starters : null;
}

/** The built-in tools that the values turn on, and the kept tools. Knowledge
 * off removes search, also when search is unavailable. */
export function builtInToolIds(
  values: AgentFormValues,
  tools: BuiltInTools,
  vectorDbEnabled: boolean
): number[] {
  const kept = values.kept_tools.filter(
    (tool) => values.enable_knowledge || tool.in_code_tool_id !== SEARCH_TOOL_ID
  );
  return [
    values.enable_knowledge && vectorDbEnabled ? tools.search : undefined,
    values.image_generation ? tools.imageGeneration : undefined,
    values.web_search ? tools.webSearch : undefined,
    values.open_url ? tools.openUrl : undefined,
    ...kept,
  ].flatMap((tool) => (tool ? [tool.id] : []));
}

/** The integrations as the server takes them, with its defaults filled. */
function integrationLinks(
  values: AgentFormValues
): NonNullable<PersonaPatchRequest["integrations"]> {
  return values.integrations.map(toIntegrationInput).map((link) => ({
    integration_id: link.integration_id,
    action_settings: {
      default: link.action_settings.default ?? "inherit",
      actions: link.action_settings.actions ?? {},
      argument_overrides: link.action_settings.argument_overrides ?? {},
    },
  }));
}

/**
 * The fields that a tab's save sends: only those of the tab that changed, so
 * a save never writes back a field that the editor cannot read, such as a
 * model hidden from the viewer.
 */
export function tabPatch(
  tab: AgentEditableTab,
  values: AgentFormValues,
  initial: AgentFormValues,
  tools: BuiltInTools,
  vectorDbEnabled: boolean
): PersonaPatchRequest {
  const patch: PersonaPatchRequest = {};
  // The values are plain data (strings, numbers, dates and arrays of them),
  // so their JSON tells a change.
  const changed = (...keys: (keyof AgentFormValues)[]) =>
    keys.some(
      (key) => JSON.stringify(values[key]) !== JSON.stringify(initial[key])
    );
  const toolIds = builtInToolIds(values, tools, vectorDbEnabled);
  const toolsChanged =
    toolIds.join() !== builtInToolIds(initial, tools, vectorDbEnabled).join();
  switch (tab) {
    case "overview":
      if (changed("description")) {
        patch.description = values.description;
        // Onyx calls an agent by its description, so an agent without one
        // cannot be called.
        if (values.description.trim() === "" && initial.allow_delegation)
          patch.allow_delegation = false;
      }
      if (changed("starter_messages"))
        patch.starter_messages = starterMessagesOf(values);
      break;
    case "instructions":
      if (changed("instructions")) patch.system_prompt = values.instructions;
      if (changed("reminders")) patch.task_prompt = values.reminders;
      if (changed("replace_base_system_prompt"))
        patch.replace_base_system_prompt = values.replace_base_system_prompt;
      break;
    case "knowledge": {
      // Knowledge off keeps nothing attached, as the switch says.
      const on = values.enable_knowledge;
      if (changed("enable_knowledge", "document_set_ids"))
        patch.document_set_ids = on ? values.document_set_ids : [];
      if (changed("enable_knowledge", "user_file_ids"))
        patch.user_file_ids = on ? values.user_file_ids : [];
      if (changed("enable_knowledge", "hierarchy_node_ids"))
        patch.hierarchy_node_ids = on ? values.hierarchy_node_ids : [];
      if (changed("enable_knowledge", "document_ids"))
        patch.document_ids = on ? values.document_ids : [];
      if (toolsChanged) patch.tool_ids = toolIds;
      break;
    }
    case "tools":
      if (toolsChanged) patch.tool_ids = toolIds;
      if (changed("integrations"))
        patch.integrations = integrationLinks(values);
      break;
    case "settings":
      if (changed("default_model_configuration_id"))
        patch.default_model_configuration_id =
          values.default_model_configuration_id;
      if (changed("knowledge_cutoff_date"))
        patch.search_start_date =
          values.knowledge_cutoff_date?.toISOString() ?? null;
      if (changed("allow_delegation"))
        patch.allow_delegation = values.allow_delegation;
      if (changed("integrations"))
        patch.integrations = integrationLinks(values);
      if (changed("label_ids")) patch.label_ids = values.label_ids;
      break;
  }
  return patch;
}

/** A new agent from the create form. A draft of the editor before the tabs
 * restores all fields, so the request carries all of them. */
export function createRequest(
  values: AgentFormValues,
  tools: BuiltInTools,
  vectorDbEnabled: boolean
): AgentUpsertParameters {
  const knowledge = values.enable_knowledge;
  return {
    name: values.name,
    description: values.description,
    system_prompt: values.instructions,
    task_prompt: values.reminders,
    replace_base_system_prompt: values.replace_base_system_prompt,
    datetime_aware: false,
    allow_delegation: values.allow_delegation,
    starter_messages: starterMessagesOf(values),
    default_model_configuration_id: values.default_model_configuration_id,
    search_start_date: values.knowledge_cutoff_date,
    document_set_ids: knowledge ? values.document_set_ids : [],
    user_file_ids: knowledge ? values.user_file_ids : [],
    hierarchy_node_ids: knowledge ? values.hierarchy_node_ids : [],
    document_ids: knowledge ? values.document_ids : [],
    tool_ids: builtInToolIds(values, tools, vectorDbEnabled),
    integrations: values.integrations.map(toIntegrationInput),
    label_ids: values.label_ids,
    is_public: false,
    users: [],
    groups: [],
    uploaded_image_id: null,
    icon_name: null,
  };
}
