"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import { FieldArray, useFormikContext } from "formik";
import { InputSwitch, InputTypeInTag, Text } from "@opal/components";
import { InputSwitchField } from "@opal/form";
import { SvgTag } from "@opal/icons";
import { InputHorizontal, InputVertical, Section } from "@opal/layouts";
import { useDocumentSets } from "@/app/admin/documents/sets/hooks";
import { useAgentLabels } from "@/lib/agents/hooks";
import type { FullAgent } from "@/lib/agents/types";
import { SimpleModelSelector } from "@/lib/languageModels/components";
import {
  useLanguageModels,
  useLanguageModelsForAgent,
} from "@/lib/languageModels/hooks";
import {
  filterModelConfigurations,
  findDefaultModelDisplayName,
} from "@/lib/languageModels/options";
import { useProjectsContext } from "@/lib/projects/providers";
import { UserFileStatus } from "@/lib/projects/types";
import { useSettings } from "@/lib/settings/hooks";
import InputDatePickerField from "@/refresh-components/form/InputDatePickerField";
import InputTextAreaField from "@/refresh-components/form/InputTextAreaField";
import InputTypeInElementField from "@/refresh-components/form/InputTypeInElementField";
import InputTypeInField from "@/refresh-components/form/InputTypeInField";
import AgentIntegrationsSection from "@/sections/agents/AgentIntegrationsSection";
import InsertUserVariableMenu from "@/sections/agents/InsertUserVariableMenu";
import ToolArgumentOverridesSection from "@/sections/agents/ToolArgumentOverridesSection";
import type {
  AgentFormValues,
  BuiltInTools,
} from "@/sections/agents/editor/agentForm";
import AgentKnowledgePane from "@/sections/knowledge/AgentKnowledgePane";
import { useDraft } from "@/hooks/useDraft";
import { restoreIntegrationDrafts } from "@/lib/agents/integrations";

/** Warns when web search is on without Open URL. */
export function FormWarningsEffect() {
  const t = useTranslations("agents");
  const { values, setStatus } = useFormikContext<AgentFormValues>();
  useEffect(() => {
    const warnings: Record<string, string> = {};
    if (values.web_search && !values.open_url)
      warnings.open_url = t("editor.warnings.openUrl");
    setStatus({ warnings });
  }, [values.web_search, values.open_url, setStatus, t]);
  return null;
}

interface AgentDraftManagerProps {
  storageKey: string;
  // Lets the parent's save-success path cancel a pending write before clearing.
  clearRef: React.RefObject<(() => void) | null>;
}

/** Headless: saves the create form while dirty and restores the draft on
 * mount. */
export function AgentDraftManager({
  storageKey,
  clearRef,
}: AgentDraftManagerProps) {
  const { values, dirty, setValues } =
    useFormikContext<Record<string, unknown>>();
  const { draft, loaded, hasDraft, save, clear } = useDraft<
    Record<string, unknown>
  >({ key: storageKey });
  const restoredRef = useRef(false);

  useEffect(() => {
    clearRef.current = clear;
    return () => {
      clearRef.current = null;
    };
  }, [clear, clearRef]);

  useEffect(() => {
    if (loaded && dirty) save(values);
  }, [values, dirty, loaded, save]);

  // Restore once read. The !dirty guard avoids clobbering if the user typed
  // before the read landed.
  useEffect(() => {
    if (!loaded || restoredRef.current) return;
    restoredRef.current = true;
    if (hasDraft && draft && !dirty) {
      // Revive the date field that JSON serialized to an ISO string. A draft
      // from an older version can lack a field, so the form values fill it.
      const cutoff = draft.knowledge_cutoff_date;
      setValues({
        ...values,
        ...draft,
        knowledge_cutoff_date:
          typeof cutoff === "string" ? new Date(cutoff) : (cutoff ?? null),
        ...(Array.isArray(draft.integrations) && {
          integrations: restoreIntegrationDrafts(draft.integrations),
        }),
      });
    }
  }, [loaded, hasDraft, draft, dirty, setValues, values]);

  return null;
}

export function NameField() {
  const t = useTranslations("agents");
  return (
    <InputVertical withLabel="name" title={t("editor.general.name.title")}>
      <InputTypeInField
        name="name"
        placeholder={t("editor.general.name.placeholder")}
      />
    </InputVertical>
  );
}

export function DescriptionField() {
  const t = useTranslations("agents");
  return (
    <InputVertical
      withLabel="description"
      title={t("editor.general.descriptionField.title")}
      suffix={t("editor.suffix.optional")}
    >
      <InputTextAreaField
        name="description"
        placeholder={t("editor.general.descriptionField.placeholder")}
      />
    </InputVertical>
  );
}

function AgentStarterMessages() {
  const t = useTranslations("agents");
  const starterExamples = [
    t("editor.starters.examples.overview"),
    t("editor.starters.examples.salesReport"),
    t("editor.starters.examples.engineeringGoals"),
    t("editor.starters.examples.todayGoals"),
  ];
  const maxStarters = starterExamples.length;
  const { values } = useFormikContext<AgentFormValues>();
  const filled = (values.starter_messages || []).filter((s) => s).length;
  const canAddMore = filled < maxStarters;
  // At least one, or the filled ones and one empty one, up to the maximum.
  const visibleCount = Math.min(
    maxStarters,
    Math.max(1, filled === 0 ? 1 : filled + (canAddMore ? 1 : 0))
  );
  return (
    <FieldArray name="starter_messages">
      {(arrayHelpers) => (
        <Section gap={2}>
          {Array.from({ length: visibleCount }, (_, i) => (
            <InputTypeInElementField
              key={`starter_messages.${i}`}
              name={`starter_messages.${i}`}
              placeholder={
                starterExamples[i] || t("editor.starters.placeholder")
              }
              onRemove={() => arrayHelpers.remove(i)}
            />
          ))}
        </Section>
      )}
    </FieldArray>
  );
}

/** The Overview tab: what the agent is for, and how a chat with it starts. */
export function OverviewFields() {
  const t = useTranslations("agents");
  return (
    <>
      <DescriptionField />
      <InputVertical
        withLabel="starter_messages"
        title={t("editor.prompts.starters.title")}
        description={t("editor.prompts.starters.description")}
        suffix={t("editor.suffix.optional")}
      >
        <AgentStarterMessages />
      </InputVertical>
    </>
  );
}

export function InstructionsField() {
  const t = useTranslations("agents");
  return (
    <InputVertical
      withLabel="instructions"
      title={t("editor.prompts.instructions.title")}
      suffix={t("editor.suffix.optional")}
      description={t("editor.prompts.instructions.description")}
    >
      <InputTextAreaField
        name="instructions"
        placeholder={t("editor.prompts.instructions.placeholder")}
        rightSection={<InsertUserVariableMenu fieldName="instructions" />}
      />
    </InputVertical>
  );
}

/** The Instructions tab: the agent's prompt and its reminders. */
export function InstructionsFields() {
  const t = useTranslations("agents");
  return (
    <>
      <InstructionsField />
      <InputVertical
        withLabel="reminders"
        title={t("editor.advanced.reminders.title")}
        suffix={t("editor.suffix.optional")}
        description={t("editor.advanced.reminders.description")}
      >
        <InputTextAreaField
          name="reminders"
          placeholder={t("editor.advanced.reminders.placeholder")}
          rightSection={<InsertUserVariableMenu fieldName="reminders" />}
        />
      </InputVertical>
      <InputHorizontal
        withLabel="replace_base_system_prompt"
        title={t("editor.advanced.overwritePrompt.title")}
        suffix={t("editor.advanced.overwritePrompt.suffix")}
        description={t("modals.viewer.overwritePrompts.description")}
      >
        <InputSwitchField name="replace_base_system_prompt" />
      </InputHorizontal>
    </>
  );
}

/** Whether a file of the values is still uploading or processing, by the
 * recent files that the projects context tracks. */
export function useFileStatus(fileIds: string[]) {
  const { allRecentFiles } = useProjectsContext();
  const status = new Map(allRecentFiles.map((file) => [file.id, file.status]));
  return {
    uploading: fileIds.some((id) => {
      const fileStatus = status.get(id);
      return fileStatus === undefined
        ? id.startsWith("temp_")
        : fileStatus === UserFileStatus.UPLOADING;
    }),
    processing: fileIds.some((id) => {
      const fileStatus = status.get(id);
      return (
        fileStatus === UserFileStatus.PROCESSING ||
        fileStatus === UserFileStatus.INDEXING
      );
    }),
  };
}

/** The Knowledge tab: the documents and sources that the agent searches. */
export function KnowledgeFields({ agent }: { agent?: FullAgent }) {
  const { values, setFieldValue } = useFormikContext<AgentFormValues>();
  const { vectorDbEnabled } = useSettings();
  const { allRecentFiles, beginUpload } = useProjectsContext();
  const { data: documentSets } = useDocumentSets();
  const { processing } = useFileStatus(values.user_file_ids);
  // The latest file IDs, so an upload's callbacks change the current form
  // state and not the state of when the upload began.
  const userFileIdsRef = useRef<string[]>(values.user_file_ids);
  useEffect(() => {
    userFileIdsRef.current = values.user_file_ids;
  }, [values.user_file_ids]);

  async function handleUploadChange(e: React.ChangeEvent<HTMLInputElement>) {
    const files = e.target.files;
    if (!files || files.length === 0) return;
    const currentFileIds = values.user_file_ids;
    try {
      // Seeded from the latest form state on the first callback, so a
      // selection changed during the upload stays. onFailure and onSuccess
      // run in the same resolution and share it.
      let workingIds: string[] | null = null;
      const seed = () => {
        if (workingIds === null) workingIds = [...userFileIdsRef.current];
        return workingIds;
      };
      const optimistic = await beginUpload(
        Array.from(files),
        null,
        (result) => {
          const uploadedFiles = result.user_files || [];
          if (uploadedFiles.length === 0) return;
          const tempToFinal = new Map(
            uploadedFiles.flatMap((file) =>
              file.temp_id ? [[file.temp_id, file.id] as const] : []
            )
          );
          workingIds = seed().map((id) => tempToFinal.get(id) ?? id);
          void setFieldValue("user_file_ids", workingIds);
        },
        (failedTempIds) => {
          // A rejected file (size or token limit) leaves the list, so it
          // does not keep Save disabled as "uploading".
          const failed = new Set(failedTempIds);
          workingIds = seed().filter((id) => !failed.has(id));
          void setFieldValue("user_file_ids", workingIds);
        }
      );
      if (optimistic)
        void setFieldValue("user_file_ids", [
          ...(currentFileIds || []),
          ...optimistic.map((file) => file.id),
        ]);
    } catch (error) {
      console.error("Upload error:", error);
    }
  }

  return (
    <AgentKnowledgePane
      enableKnowledge={values.enable_knowledge}
      onEnableKnowledgeChange={(enabled) =>
        void setFieldValue("enable_knowledge", enabled)
      }
      selectedSources={values.selected_sources}
      onSourcesChange={(sources) =>
        void setFieldValue("selected_sources", sources)
      }
      documentSets={documentSets ?? []}
      selectedDocumentSetIds={values.document_set_ids}
      onDocumentSetIdsChange={(ids) =>
        void setFieldValue("document_set_ids", ids)
      }
      selectedDocumentIds={values.document_ids}
      onDocumentIdsChange={(ids) => void setFieldValue("document_ids", ids)}
      selectedFolderIds={values.hierarchy_node_ids}
      onFolderIdsChange={(ids) => void setFieldValue("hierarchy_node_ids", ids)}
      selectedFileIds={values.user_file_ids}
      onFileIdsChange={(ids) => void setFieldValue("user_file_ids", ids)}
      allRecentFiles={allRecentFiles}
      onUploadChange={(e) => void handleUploadChange(e)}
      hasProcessingFiles={processing}
      initialAttachedDocuments={agent?.attached_documents}
      initialHierarchyNodes={agent?.hierarchy_nodes}
      vectorDbEnabled={vectorDbEnabled}
    />
  );
}

/** The Tools tab: the built-in actions and the integrations. */
export function ToolsFields({ tools }: { tools: BuiltInTools }) {
  const t = useTranslations("agents");
  const { values, setFieldValue } = useFormikContext<AgentFormValues>();
  return (
    <>
      <InputHorizontal
        withLabel="image_generation"
        title={t("editor.actions.imageGeneration.title")}
        description={t("editor.actions.imageGeneration.description")}
        disabled={!tools.imageGeneration}
        disabledTooltip={
          tools.imageGeneration
            ? undefined
            : t("editor.actions.imageGeneration.unavailable.tooltip")
        }
      >
        <InputSwitchField name="image_generation" />
      </InputHorizontal>
      <InputHorizontal
        withLabel="web_search"
        title={t("editor.actions.webSearch.title")}
        description={t("editor.actions.webSearch.description")}
        disabled={!tools.webSearch}
      >
        <InputSwitchField name="web_search" />
      </InputHorizontal>
      <InputHorizontal
        withLabel="open_url"
        title={t("editor.actions.openUrl.title")}
        description={t("editor.actions.openUrl.description")}
        disabled={!tools.openUrl}
      >
        <InputSwitchField name="open_url" />
      </InputHorizontal>
      <AgentIntegrationsSection
        value={values.integrations}
        onChange={(integrations) =>
          void setFieldValue("integrations", integrations)
        }
      />
    </>
  );
}

function LabelsField() {
  const t = useTranslations("agents");
  const { values, setFieldValue } = useFormikContext<AgentFormValues>();
  const { labels: allLabels, createLabel } = useAgentLabels();
  const [input, setInput] = useState("");
  const addLabel = useCallback(
    async (name: string) => {
      const trimmed = name.trim();
      if (!trimmed) return;
      const existing = allLabels?.find(
        (label) => label.name.toLowerCase() === trimmed.toLowerCase()
      );
      const label = existing ?? (await createLabel(trimmed));
      if (label && !values.label_ids.includes(label.id))
        void setFieldValue("label_ids", [...values.label_ids, label.id]);
      setInput("");
    },
    [allLabels, createLabel, setFieldValue, values.label_ids]
  );
  return (
    <Section gap={1} alignItems="stretch">
      <InputTypeInTag
        tags={(allLabels ?? [])
          .filter((label) => values.label_ids.includes(label.id))
          .map((label) => ({ id: String(label.id), label: label.name }))}
        onRemoveTag={(id) =>
          void setFieldValue(
            "label_ids",
            values.label_ids.filter((labelId) => labelId !== Number(id))
          )
        }
        onAdd={(name) => void addLabel(name)}
        value={input}
        onChange={setInput}
        placeholder={t("editor.share.labels.placeholder")}
        icon={SvgTag}
      />
      <Text as="p" font="secondary-body" color="text-03">
        {t("editor.share.labels.description")}
      </Text>
    </Section>
  );
}

/** The Settings tab: the model, the knowledge cutoff, whether Onyx can call
 * the agent, the argument overrides and the labels. */
export function SettingsFields({ agent }: { agent: FullAgent }) {
  const t = useTranslations("agents");
  const { values, setFieldValue } = useFormikContext<AgentFormValues>();
  const { appName, hide_provider_grouping: hideProviderGrouping } =
    useSettings();
  // The providers this agent may use.
  const { llmProviders: agentLlmProviders } = useLanguageModelsForAgent(
    agent.id
  );
  // The Global Default row names the workspace default, which only the
  // unscoped list is sure to carry.
  const { llmProviders: globalLlmProviders, defaultText } = useLanguageModels();
  // The draft's description: edit mode can set it on Overview first.
  const noDescription = values.description.trim() === "";
  return (
    <>
      <InputHorizontal
        withLabel="llm_model"
        title={t("modals.viewer.defaultModel.title")}
        description={t("modals.viewer.defaultModel.description", { appName })}
      >
        <SimpleModelSelector
          nullable
          globalDefault={{
            description: findDefaultModelDisplayName(
              globalLlmProviders,
              defaultText
            ),
          }}
          providers={filterModelConfigurations(agentLlmProviders ?? [], {
            keep: values.default_model_configuration_id,
          })}
          value={values.default_model_configuration_id}
          grouped={!hideProviderGrouping}
          onChange={(modelConfigurationId) =>
            void setFieldValue(
              "default_model_configuration_id",
              modelConfigurationId
            )
          }
        />
      </InputHorizontal>
      <InputHorizontal
        withLabel="knowledge_cutoff_date"
        title={t("modals.viewer.knowledgeCutoff.title")}
        suffix={t("editor.suffix.optional")}
        description={t("modals.viewer.knowledgeCutoff.description")}
      >
        <InputDatePickerField
          name="knowledge_cutoff_date"
          maxDate={new Date()}
        />
      </InputHorizontal>
      <InputHorizontal
        withLabel="allow_delegation"
        title={t("editor.advanced.allowDelegation.title", { appName })}
        description={t("editor.advanced.allowDelegation.description", {
          appName,
        })}
        disabled={noDescription}
      >
        {/* Onyx picks an agent by its description; Overview sets it. */}
        {noDescription ? (
          <InputSwitch
            id="allow_delegation"
            name="allow_delegation"
            checked={false}
            disabled
          />
        ) : (
          <InputSwitchField name="allow_delegation" />
        )}
      </InputHorizontal>
      <InputVertical
        withLabel="label_ids"
        title={t("page.settings.labels")}
        suffix={t("editor.suffix.optional")}
      >
        <LabelsField />
      </InputVertical>
      <ToolArgumentOverridesSection
        value={values.integrations}
        onChange={(integrations) =>
          void setFieldValue("integrations", integrations)
        }
      />
    </>
  );
}
