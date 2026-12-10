"use client";

import { useMemo } from "react";
import { useTranslations } from "next-intl";
import { SvgSlash } from "@opal/icons";
import { toast, useErrorToast } from "@opal/layouts";
import { markdown } from "@opal/utils";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { useAdminLanguageModels } from "@/lib/languageModels/hooks";
import { DefaultModelRow } from "@/lib/languageModels/components";
import { filterModelConfigurations } from "@/lib/languageModels/options";
import { findProviderOwningModelConfig } from "@/lib/languageModels/utils";
import { useSettings } from "@/lib/settings/hooks";
import type { DefaultModel } from "@/lib/languageModels/types";
import type { ModelCapability } from "@/lib/languageModels/capabilities";
import {
  deleteDefaultAutoApprovalModel,
  deleteDefaultChatNamingModel,
  deleteDefaultMemoryDreamingModel,
  deleteDefaultSearchSelectionModel,
  setDefaultAutoApprovalModel,
  setDefaultChatNamingModel,
  setDefaultMemoryDreamingModel,
  setDefaultSearchSelectionModel,
} from "@/lib/languageModels/svc";

// Background tasks with their own language model. Each row reads and writes
// one designation; the Global Default row leaves it unset.
type TaskModel =
  | "chatNaming"
  | "searchSelection"
  | "memoryDreaming"
  | "autoApproval";

const TASK_COPY = {
  chatNaming: {
    section: "chatNaming",
    updateFailed: "toasts.chatNamingUpdateFailed",
  },
  searchSelection: {
    section: "searchDecisionModel",
    updateFailed: "toasts.searchDecisionUpdateFailed",
  },
  autoApproval: {
    section: "autoApprovalModel",
    updateFailed: "toasts.autoApprovalUpdateFailed",
  },
  memoryDreaming: {
    section: "memoryDreamingModel",
    updateFailed: "toasts.memoryDreamingModelUpdateFailed",
  },
} as const;

// The models each task can run on: search selection takes a decision model
// as well as a chat model, and auto approval only a decision model.
const TASK_CAPABILITIES: Record<TaskModel, readonly ModelCapability[]> = {
  chatNaming: ["chat"],
  searchSelection: ["chat", "decision"],
  memoryDreaming: ["chat"],
  autoApproval: ["decision"],
};

const SAVE_TASK_MODEL = {
  chatNaming: setDefaultChatNamingModel,
  searchSelection: setDefaultSearchSelectionModel,
  memoryDreaming: setDefaultMemoryDreamingModel,
  autoApproval: setDefaultAutoApprovalModel,
} as const;

const CLEAR_TASK_MODEL = {
  chatNaming: deleteDefaultChatNamingModel,
  searchSelection: deleteDefaultSearchSelectionModel,
  memoryDreaming: deleteDefaultMemoryDreamingModel,
  autoApproval: deleteDefaultAutoApprovalModel,
} as const;

interface TaskModelSettingProps {
  task: TaskModel;
  /** Disables the select, e.g. while the page has no chat models. */
  disabled?: boolean;
}

function TaskModelSetting({ task, disabled }: TaskModelSettingProps) {
  const t = useTranslations("admin.chatPreferences");
  const tModels = useTranslations("admin.languageModels");
  const settings = useSettings();
  const {
    llmProviders,
    defaultChatNaming,
    defaultSearchSelection,
    defaultMemoryDreaming,
    defaultAutoApproval,
    modelPaging,
    refetch,
    error,
  } = useAdminLanguageModels();
  const copy = TASK_COPY[task];
  const capabilities = TASK_CAPABILITIES[task];
  const current = {
    chatNaming: defaultChatNaming,
    searchSelection: defaultSearchSelection,
    memoryDreaming: defaultMemoryDreaming,
    autoApproval: defaultAutoApproval,
  }[task];

  const modelConfigId = useMemo(() => {
    if (!current || !llmProviders) return null;
    const provider = llmProviders.find((p) => p.id === current.provider_id);
    return (
      provider?.model_configurations.find((m) => m.name === current.model_name)
        ?.id ?? null
    );
  }, [current, llmProviders]);

  async function handleChange(model: DefaultModel | null) {
    try {
      if (model) {
        await SAVE_TASK_MODEL[task](model.provider_id, model.model_name);
      } else {
        await CLEAR_TASK_MODEL[task]();
      }
      await refetch();
    } catch (error) {
      toast.error(
        error instanceof Error && error.message
          ? error.message
          : t(copy.updateFailed)
      );
    }
  }

  useErrorToast(error, {
    // One per row, so a row that unmounts closes only its own toast.
    id: `task-models-load-failed-${task}`,
    message: t("taskModels.loadFailed"),
    retry: {
      label: t("taskModels.retry.label"),
      onRetry: () => void refetch(),
    },
  });

  const providers = llmProviders
    ? filterModelConfigurations(llmProviders, {
        keep: modelConfigId,
        capabilities,
      })
    : [];
  // A row with no model to pick says which kind of model it needs. While
  // more models can exist, the select stays open so server search can find one.
  const unavailable =
    llmProviders !== undefined &&
    providers.length === 0 &&
    !modelPaging?.hasMore
      ? markdown(
          tModels(
            capabilities.includes("chat")
              ? "sections.chat.empty"
              : "sections.decisions.empty",
            { url: ADMIN_ROUTES.AI_PROVIDERS.path }
          )
        )
      : undefined;

  return (
    <DefaultModelRow
      nullable
      title={t(`${copy.section}.title`)}
      description={t(`${copy.section}.description`)}
      loading={!llmProviders && !error}
      unavailable={unavailable}
      // Unset, a task runs on the chat's own model, and no model decides
      // Auto calls.
      globalDefault={
        task === "autoApproval"
          ? {
              icon: SvgSlash,
              label: t("taskModels.disableAutoApproval.label"),
            }
          : { label: t("taskModels.chatDefault.label") }
      }
      providers={providers}
      capabilities={capabilities}
      value={modelConfigId}
      disabled={disabled || !!error}
      isError={error ? true : undefined}
      grouped={!settings.hide_provider_grouping}
      modelPaging={modelPaging}
      onChange={(modelConfigurationId) => {
        if (modelConfigurationId === null) return handleChange(null);
        if (!llmProviders) return;
        const provider = findProviderOwningModelConfig(
          llmProviders,
          modelConfigurationId
        );
        const model = provider?.model_configurations.find(
          (configuration) => configuration.id === modelConfigurationId
        );
        if (!provider || !model) {
          toast.error(t("toasts.providerResolveFailed"));
          return;
        }
        return handleChange({
          provider_id: provider.id,
          model_name: model.name,
        });
      }}
    />
  );
}

/** Model that names chat sessions. */
export function ChatNamingModelSetting({
  disabled,
}: Pick<TaskModelSettingProps, "disabled">) {
  return <TaskModelSetting task="chatNaming" disabled={disabled} />;
}

/** Model that tidies each user's memory once a day. */
export function MemoryDreamingModelSetting({
  disabled,
}: Pick<TaskModelSettingProps, "disabled">) {
  return <TaskModelSetting task="memoryDreaming" disabled={disabled} />;
}

/**
 * Model that picks which retrieved documents an answer uses. Unset, search
 * uses the chat's own model.
 */
export function SearchSelectionModelSetting({
  disabled,
}: Pick<TaskModelSettingProps, "disabled">) {
  return <TaskModelSetting task="searchSelection" disabled={disabled} />;
}

/**
 * Model that decides whether a call of an Auto action runs without asking.
 * Unset, no model decides and each Auto call asks the user.
 */
export function AutoApprovalModelSetting({
  disabled,
}: Pick<TaskModelSettingProps, "disabled">) {
  return <TaskModelSetting task="autoApproval" disabled={disabled} />;
}
