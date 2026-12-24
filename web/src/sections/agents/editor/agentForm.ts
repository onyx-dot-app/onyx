import type { PersonaPatchRequest } from "@onyx-ai/shared/api";
import type { FormikErrors } from "formik";
import { useTranslations } from "next-intl";
import * as Yup from "yup";
import type { ValidSources } from "@/lib/connectors/types/source";
import {
  MAX_CHARACTERS_AGENT_DESCRIPTION,
  MAX_CHARACTERS_STARTER_MESSAGE,
} from "@/lib/constants";
import { isDateInFuture } from "@/lib/dateUtils";
import {
  argumentOverrideError,
  draftFromLink,
  hasArgumentOverrideErrors,
  toIntegrationInput,
  type AgentIntegrationDraft,
} from "@/lib/agents/integrations";
import type { ShareDraftState } from "@/lib/agents/components";
import type { AgentUpsertParameters, FullAgent } from "@/lib/agents/types";
import {
  AGENT_EDITABLE_TABS,
  type AgentEditableTab,
} from "@/lib/customize/paths";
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

/** A draft of share levels; only a restored draft of the old editor has one. */
function noShareDraft(): ShareDraftState | null {
  return null;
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
    // Fields that only a restored draft of the editor before the tabs sets;
    // Create carries them, so the draft loses nothing.
    icon_name: agent?.icon_name ?? null,
    uploaded_image_id: agent?.uploaded_image_id ?? null,
    is_public: agent?.is_public ?? false,
    shared_user_ids: agent?.users?.map((user) => user.id) ?? [],
    shared_group_ids: agent?.groups ?? [],
    shared_draft: noShareDraft(),
  };
}

export type AgentFormValues = ReturnType<typeof agentFormValues>;

/** The fields of the create form. */
const CREATE_FIELDS = ["name", "description", "instructions"] as const;

/** The validation of the agent's edit form, or of the short create form,
 * which validates only the fields that it shows. */
export function useAgentFormSchema(form: "agent" | "create") {
  const t = useTranslations("agents");
  const schema = Yup.object({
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
  });
  return form === "create" ? schema.pick(CREATE_FIELDS) : schema;
}

/** The part of the values that each tab shows, for its unsaved-changes dot.
 * The Tools tab sets the integrations and their actions; the Settings tab
 * sets their argument overrides. */
const TAB_PARTS = {
  overview: (values: AgentFormValues) => [
    values.description,
    values.starter_messages,
  ],
  instructions: (values: AgentFormValues) => [
    values.instructions,
    values.reminders,
    values.replace_base_system_prompt,
  ],
  knowledge: (values: AgentFormValues) => [
    values.enable_knowledge,
    values.document_set_ids,
    values.document_ids,
    values.hierarchy_node_ids,
    values.user_file_ids,
  ],
  tools: (values: AgentFormValues) => [
    values.image_generation,
    values.web_search,
    values.open_url,
    values.integrations.map((draft) => [
      draft.integration_id,
      draft.default,
      draft.actions,
    ]),
  ],
  settings: (values: AgentFormValues) => [
    values.default_model_configuration_id,
    values.knowledge_cutoff_date,
    values.allow_delegation,
    values.label_ids,
    values.integrations.map((draft) => [
      draft.integration_id,
      draft.argument_overrides,
    ]),
  ],
} satisfies Record<AgentEditableTab, (values: AgentFormValues) => unknown[]>;

/** The tabs whose values differ from the values when the edit started. The
 * values are plain data, so their JSON tells a change. */
export function changedTabs(
  values: AgentFormValues,
  initial: AgentFormValues
): Set<AgentEditableTab> {
  return new Set(
    AGENT_EDITABLE_TABS.filter(
      (tab) =>
        JSON.stringify(TAB_PARTS[tab](values)) !==
        JSON.stringify(TAB_PARTS[tab](initial))
    )
  );
}

/** The tab that shows each field that can have an error. */
const ERROR_TABS: Partial<Record<keyof AgentFormValues, AgentEditableTab>> = {
  description: "overview",
  starter_messages: "overview",
  instructions: "instructions",
  reminders: "instructions",
  document_set_ids: "knowledge",
  document_ids: "knowledge",
  hierarchy_node_ids: "knowledge",
  user_file_ids: "knowledge",
  default_model_configuration_id: "settings",
  knowledge_cutoff_date: "settings",
  integrations: "settings",
};

/** The first tab, in page order, with a field that has an error, and the
 * name of that field's input, such as `starter_messages.3` for a list. */
export function firstError(
  errors: FormikErrors<AgentFormValues>
): { tab: AgentEditableTab; field: string } | null {
  const fields = Object.keys(errors).flatMap((key) =>
    isFormField(key) && ERROR_TABS[key] ? [key] : []
  );
  for (const tab of AGENT_EDITABLE_TABS) {
    const field = fields.find((key) => ERROR_TABS[key] === tab);
    if (!field) continue;
    const error: unknown = errors[field];
    const index = Array.isArray(error)
      ? error.findIndex((item) => Boolean(item))
      : -1;
    return { tab, field: index >= 0 ? `${field}.${index}` : field };
  }
  return null;
}

function isFormField(key: string): key is keyof AgentFormValues {
  return key in ERROR_TABS;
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
): NonNullable<PersonaPatchRequest["set_integrations"]> {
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
 * The fields that a save sends: only those that changed since the edit
 * started, on every tab, so a save never writes back a field that the editor
 * cannot read, such as a model hidden from the viewer. One request saves them
 * all, so they go live together.
 */
export function agentPatch(
  values: AgentFormValues,
  initial: AgentFormValues,
  tools: BuiltInTools,
  vectorDbEnabled: boolean
): PersonaPatchRequest {
  const patch: PersonaPatchRequest = {};
  const changed = (...keys: (keyof AgentFormValues)[]) =>
    keys.some(
      (key) => JSON.stringify(values[key]) !== JSON.stringify(initial[key])
    );
  if (changed("description")) patch.description = values.description;
  if (changed("starter_messages"))
    patch.starter_messages = starterMessagesOf(values);
  if (changed("instructions")) patch.system_prompt = values.instructions;
  if (changed("reminders")) patch.task_prompt = values.reminders;
  if (changed("replace_base_system_prompt"))
    patch.replace_base_system_prompt = values.replace_base_system_prompt;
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
  // Tools and integration links go as changes, so a save does not undo
  // another editor's change to the tools or links this one did not change.
  const toolIds = builtInToolIds(values, tools, vectorDbEnabled);
  const initialToolIds = builtInToolIds(initial, tools, vectorDbEnabled);
  const addTools = toolIds.filter((id) => !initialToolIds.includes(id));
  const removeTools = initialToolIds.filter((id) => !toolIds.includes(id));
  if (addTools.length > 0) patch.add_tool_ids = addTools;
  if (removeTools.length > 0) patch.remove_tool_ids = removeTools;
  const links = integrationLinks(values);
  const initialLinks = integrationLinks(initial);
  const setLinks = links.filter(
    (link) =>
      JSON.stringify(link) !==
      JSON.stringify(
        initialLinks.find((old) => old.integration_id === link.integration_id)
      )
  );
  const removeLinks = initialLinks
    .filter(
      (old) => !links.some((link) => link.integration_id === old.integration_id)
    )
    .map((old) => old.integration_id);
  if (setLinks.length > 0) patch.set_integrations = setLinks;
  if (removeLinks.length > 0) patch.remove_integration_ids = removeLinks;
  if (changed("default_model_configuration_id"))
    patch.default_model_configuration_id =
      values.default_model_configuration_id;
  if (changed("knowledge_cutoff_date"))
    patch.search_start_date =
      values.knowledge_cutoff_date?.toISOString() ?? null;
  // Onyx calls an agent by its description, so an agent without one cannot
  // be called, whatever the switch holds.
  const delegation =
    values.description.trim() !== "" && values.allow_delegation;
  if (delegation !== initial.allow_delegation)
    patch.allow_delegation = delegation;
  if (changed("label_ids")) patch.label_ids = values.label_ids;
  return patch;
}

/** The argument overrides of a restored draft that are not valid, as
 * "Integration: argument = value". Create leaves them out and shows them, so
 * the user can set them again on the agent's Settings tab. */
export function invalidOverrides(values: AgentFormValues): string[] {
  return values.integrations.flatMap((draft) =>
    draft.argument_overrides
      .filter((row) => argumentOverrideError(row) !== null)
      .map((row) => `${draft.integration_name}: ${row.argument} = ${row.value}`)
  );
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
    // An override that a restored draft holds but the short form cannot show
    // goes only when it is valid, so it cannot block the create.
    integrations: values.integrations
      .map((draft) => ({
        ...draft,
        argument_overrides: draft.argument_overrides.filter(
          (row) => argumentOverrideError(row) === null
        ),
      }))
      .map(toIntegrationInput),
    label_ids: values.label_ids,
    is_public: values.is_public,
    users: values.shared_user_ids,
    groups: values.shared_group_ids,
    uploaded_image_id: values.uploaded_image_id,
    icon_name: values.icon_name,
  };
}
