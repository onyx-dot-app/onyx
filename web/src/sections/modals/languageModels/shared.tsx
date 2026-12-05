"use client";

import { IconLoader, PageLoader } from "@opal/loaders";
import { useProviderImageModels } from "@/lib/imageGeneration/hooks";
import type { ImageGenerationProviderModel } from "@/lib/imageGeneration/types";
import React, {
  createContext,
  useContext,
  useEffect,
  useRef,
  useState,
} from "react";
import { useTranslations } from "next-intl";
import { Formik, Form, getIn, useFormikContext } from "formik";
import type { FormikConfig, FormikHelpers } from "formik";
import {
  DefaultChoiceRows,
  buildDefaultChanges,
  choicesComplete,
  useCurrentDefaults,
  useDefaultCandidates,
  type CurrentDefault,
  type DefaultChoices,
} from "@/sections/modals/languageModels/defaults";
import { cn, countryCodeToFlag } from "@opal/utils";
import { markdown } from "@opal/utils";
import { Hoverable } from "@opal/core";
import { useTierAtLeast } from "@/lib/tiers/hooks";
import { Tier } from "@/lib/tiers/types";
import { useAgents } from "@/lib/agents/hooks";
import { useUserGroups } from "@/lib/hooks";
import type {
  LLMProviderPurpose,
  LLMProviderView,
  ModelConfiguration,
} from "@/lib/languageModels/types";
import InputTypeInField from "@/refresh-components/form/InputTypeInField";
import { InputTypeIn } from "@opal/components";
import { InputSingleComboBox } from "@opal/components";
import { InputSingleSelect } from "@opal/components";
import PasswordInputTypeInField from "@/refresh-components/form/PasswordInputTypeInField";
import { InputSwitch } from "@opal/components";
import { Button } from "@opal/components";
import { Text } from "@opal/components";
import {
  BaseLLMFormValues,
  withFetchedModels,
  type ImageModelChange,
} from "@/sections/modals/languageModels/utils";
import type { RichStr } from "@opal/types";
import {
  Content,
  InputDivider,
  InputHorizontal,
  InputPadder,
  InputVertical,
  Section as OpalSection,
  toast,
  Section,
} from "@opal/layouts";
import {
  ModelSettingsPopover,
  type ModelSettingsPatch,
} from "@/sections/modals/languageModels/ModelSettingsPopover";
import { getProvider, sectionProductName } from "@/lib/languageModels/utils";
import {
  useModelDisplayName,
  useWellKnownLLMProvider,
} from "@/lib/languageModels/hooks";
import { useProviderNames } from "@/lib/languageModels/useProviderNames";
import {
  SvgArrowExchange,
  SvgChevronLeft,
  SvgOnyxOctagon,
  SvgOrganization,
  SvgPlusCircle,
  SvgRefreshCw,
  SvgSparkle,
  SvgUserManage,
  SvgUsers,
  SvgX,
} from "@opal/icons";
import SvgOnyxLogo from "@opal/logos/onyx-logo";
import { Card, Tabs, useCreateModal, type BadgeProps } from "@opal/components";
import {
  useDefaultRoleBadges,
  type ModelRoleName,
} from "@/lib/badges/components";
import {
  useCapabilityBadge,
  type Capability,
} from "@/lib/languageModels/capabilities";
import {
  ModelsCard,
  SelectableModelRow,
  useModelCapabilityFilter,
} from "@/lib/languageModels/components";
import { ContentAction } from "@opal/layouts";
import AgentAvatar from "@/refresh-components/avatars/AgentAvatar";
import useUsers from "@/hooks/useUsers";
import { Modal } from "@opal/components";
import { useSettings } from "@/lib/settings/hooks";

/** How long a save may run before the footer says it is taking a while. */
const SLOW_SAVE_NOTICE_MS = 10_000;

/** The provider type the open modal configures, e.g. "openai". */
const ProviderNameContext = createContext("");
/** The section the open modal's row serves. Its Models list lists only that
 *  section's models, and only a chat row holds image models. */
const PurposeContext = createContext<LLMProviderPurpose>("chat");

/** The provider's image models, or none when the modal's row cannot hold
 *  them. */
function useModalImageModels(
  llmProviderId: number | undefined,
  providerName: string,
  enabled: boolean
): ImageGenerationProviderModel[] | undefined {
  const models = useProviderImageModels(llmProviderId, providerName);
  return enabled ? models : [];
}

// ─── DisplayNameField ────────────────────────────────────────────────────────

export interface DisplayNameFieldProps {
  disabled?: boolean;
  /** The provider cannot save without a name, so the field reads as
   *  required, not optional. */
  required?: boolean;
}

export function DisplayNameField({
  disabled,
  required,
}: DisplayNameFieldProps = {}) {
  const t = useTranslations("admin.languageModels.modals");
  return (
    <InputPadder>
      <InputVertical
        withLabel="name"
        title={t("setup.displayNameField.title")}
        suffix={required ? undefined : t("setup.optionalSuffix.label")}
        subDescription={t("setup.displayNameField.description")}
      >
        <InputTypeInField
          name="name"
          placeholder={t("setup.displayNameField.placeholder")}
          variant={disabled ? "disabled" : undefined}
          aria-required={required || undefined}
        />
      </InputVertical>
    </InputPadder>
  );
}

// ─── APIKeyField ─────────────────────────────────────────────────────────────

export interface APIKeyFieldProps {
  /** Formik field name. @default "api_key" */
  name?: string;
  optional?: boolean;
  providerName?: string;
  subDescription?: string | RichStr;
}
export function APIKeyField({
  name = "api_key",
  optional = false,
  providerName,
  subDescription,
}: APIKeyFieldProps) {
  const t = useTranslations("admin.languageModels.modals");
  const { initialValues } = useFormikContext<BaseLLMFormValues>();
  // On edit, the initial value is the backend's masked stored key.
  const storedValue: unknown = getIn(initialValues, name);
  const existingValue =
    typeof storedValue === "string" && storedValue ? storedValue : undefined;
  return (
    <InputPadder>
      <InputVertical
        withLabel={name}
        title={t("setup.apiKeyField.title")}
        subDescription={
          subDescription
            ? subDescription
            : providerName
              ? t("setup.apiKeyField.providerDescription", {
                  provider: providerName,
                })
              : t("setup.apiKeyField.description")
        }
        suffix={optional ? t("setup.optionalSuffix.label") : undefined}
      >
        <PasswordInputTypeInField
          name={name}
          existingValue={existingValue}
          aria-required={!optional || undefined}
        />
      </InputVertical>
    </InputPadder>
  );
}

// ─── APIBaseField ───────────────────────────────────────────────────────────

/**
 * Builds the API Base URL `subDescription` for self-hosted and custom
 * providers. These point at a service on the admin's own machine, which
 * `localhost` does not reach from inside a container — so when Onyx is
 * containerized, a note about `host.docker.internal` goes between
 * `description` and `suffix`.
 */
export function useApiBaseSubDescription(
  description?: string,
  suffix?: string
): RichStr | undefined {
  const t = useTranslations("admin.languageModels.modals");
  const settings = useSettings();
  const sentences = [
    description,
    settings.is_containerized
      ? t("setup.apiBaseField.containerizedNote", {
          appName: settings.appName,
        })
      : undefined,
    suffix,
  ].filter((sentence) => sentence !== undefined);
  return sentences.length > 0 ? markdown(sentences.join(" ")) : undefined;
}

export interface APIBaseFieldProps {
  optional?: boolean;
  subDescription?: string | RichStr;
  placeholder?: string;
  /** Rendered inside the input on the right (e.g. a restore-default control). */
  rightChildren?: React.ReactNode;
}
export function APIBaseField({
  optional = false,
  subDescription,
  placeholder,
  rightChildren,
}: APIBaseFieldProps) {
  const t = useTranslations("admin.languageModels.modals");
  const tPlaceholders = useTranslations("common.placeholders");
  return (
    <InputPadder>
      <InputVertical
        withLabel="api_base"
        title={t("setup.apiBaseField.title")}
        subDescription={subDescription}
        suffix={optional ? t("setup.optionalSuffix.label") : undefined}
      >
        <InputTypeInField
          name="api_base"
          placeholder={placeholder ?? tPlaceholders("url")}
          rightChildren={rightChildren}
          aria-required={!optional || undefined}
        />
      </InputVertical>
    </InputPadder>
  );
}

// ─── TargetUriField ─────────────────────────────────────────────────────────

export interface TargetUriFieldProps {
  /** Formik field name. @default "target_uri" */
  name?: string;
  subDescription: string | RichStr;
  placeholder: string;
}

/** An Azure endpoint URL (Azure OpenAI, Azure Speech). */
export function TargetUriField({
  name = "target_uri",
  subDescription,
  placeholder,
}: TargetUriFieldProps) {
  const t = useTranslations("admin.languageModels.modals");
  return (
    <InputPadder>
      <InputVertical
        withLabel={name}
        title={t("setup.targetUriField.title")}
        subDescription={subDescription}
      >
        <InputTypeInField
          name={name}
          placeholder={placeholder}
          // Both Azure services need the endpoint.
          aria-required
        />
      </InputVertical>
    </InputPadder>
  );
}

// ─── ModalTabs ──────────────────────────────────────────────────────────────

export interface ModalTabsProps {
  value: string;
  onValueChange: (value: string) => void;
  /** `Tabs.List`, then any `Tabs.Content` panels. */
  children: React.ReactNode;
}

/**
 * Tabs that pick how a provider connects (a mode, or where it runs). A naked
 * input group: the padder adds the 0.5rem the modal body does not, and the
 * panels' inputs sit under the list in the same group.
 */
export function ModalTabs({ value, onValueChange, children }: ModalTabsProps) {
  return (
    <InputPadder>
      <Tabs value={value} onValueChange={onValueChange}>
        <Section gap={1} alignItems="stretch">
          {children}
        </Section>
      </Tabs>
    </InputPadder>
  );
}

// ─── ModelsAccessField ──────────────────────────────────────────────────────

/** Prefix used to distinguish group IDs from agent IDs in the combobox. */
const GROUP_PREFIX = "group:";
const AGENT_PREFIX = "agent:";

export function ModelAccessField() {
  const t = useTranslations("admin.languageModels.modals");
  const formikProps = useFormikContext<BaseLLMFormValues>();
  const { agents } = useAgents();
  const { data: userGroups, isLoading: userGroupsIsLoading } = useUserGroups();
  const { data: usersData } = useUsers({ includeApiKeys: false });
  const businessTier = useTierAtLeast(Tier.BUSINESS);

  const adminCount = usersData?.accepted.filter((u) => u.is_admin).length ?? 0;

  const isPublic = formikProps.values.is_public;
  const selectedGroupIds = formikProps.values.groups ?? [];
  const selectedAgentIds = formikProps.values.personas ?? [];

  // Build a flat list of combobox options from groups + agents
  const groupOptions =
    businessTier && !userGroupsIsLoading && userGroups
      ? userGroups.map((g) => ({
          value: `${GROUP_PREFIX}${g.id}`,
          title: g.name,
          description: t("access.groupOption.description"),
        }))
      : [];

  const agentOptions = agents.map((a) => ({
    value: `${AGENT_PREFIX}${a.id}`,
    title: a.name,
    description: t("access.agentOption.description"),
  }));

  // Exclude already-selected items from the dropdown
  const selectedKeys = new Set([
    ...selectedGroupIds.map((id) => `${GROUP_PREFIX}${id}`),
    ...selectedAgentIds.map((id) => `${AGENT_PREFIX}${id}`),
  ]);

  const availableOptions = [...groupOptions, ...agentOptions].filter(
    (opt) => !selectedKeys.has(opt.value)
  );

  // Resolve selected IDs back to full objects for display
  const groupById = new Map((userGroups ?? []).map((g) => [g.id, g]));
  const agentMap = new Map(agents.map((a) => [a.id, a]));

  function handleAccessChange(value: string) {
    if (value === "public") {
      formikProps.setFieldValue("is_public", true);
      formikProps.setFieldValue("groups", []);
      formikProps.setFieldValue("personas", []);
    } else {
      formikProps.setFieldValue("is_public", false);
    }
  }

  function handleSelect(compositeValue: string) {
    if (compositeValue.startsWith(GROUP_PREFIX)) {
      const id = Number(compositeValue.slice(GROUP_PREFIX.length));
      if (!selectedGroupIds.includes(id)) {
        formikProps.setFieldValue("groups", [...selectedGroupIds, id]);
      }
    } else if (compositeValue.startsWith(AGENT_PREFIX)) {
      const id = Number(compositeValue.slice(AGENT_PREFIX.length));
      if (!selectedAgentIds.includes(id)) {
        formikProps.setFieldValue("personas", [...selectedAgentIds, id]);
      }
    }
  }

  function handleRemoveGroup(id: number) {
    formikProps.setFieldValue(
      "groups",
      selectedGroupIds.filter((gid) => gid !== id)
    );
  }

  function handleRemoveAgent(id: number) {
    formikProps.setFieldValue(
      "personas",
      selectedAgentIds.filter((aid) => aid !== id)
    );
  }

  return (
    <div className="flex flex-col w-full">
      <InputPadder>
        <InputHorizontal
          withLabel="is_public"
          title={t("access.field.title")}
          description={t("access.field.description")}
        >
          <InputSingleSelect
            value={isPublic ? "public" : "private"}
            onValueChange={handleAccessChange}
            defaultOption="public"
            placeholder={t("access.select.placeholder")}
            options={[
              {
                value: "public",
                title: t("access.public.label"),
                icon: SvgOrganization,
              },
              {
                value: "private",
                title: t("access.private.label"),
                icon: SvgUsers,
              },
            ]}
          />
        </InputHorizontal>
      </InputPadder>

      {!isPublic && (
        <Card color="background-tint-00" border="none" padding={2}>
          <Section gap={2}>
            <InputSingleComboBox
              placeholder={t("access.comboBox.placeholder")}
              value=""
              onChange={() => {}}
              onValueChange={handleSelect}
              options={availableOptions}
              searchIcon
            />

            <Card color="background-tint-01" border="none" padding={2}>
              <ContentAction
                font="main-ui-action"
                icon={SvgUserManage}
                title={t("access.admin.title")}
                description={t("access.memberCount.label", {
                  count: adminCount,
                })}
                rightChildren={
                  <Text font="secondary-body" color="text-03">
                    {t("access.admin.sharedNote")}
                  </Text>
                }
                padding={0}
              />
            </Card>
            {selectedGroupIds.length > 0 && (
              <div className="grid grid-cols-2 gap-1 w-full">
                {selectedGroupIds.map((id) => {
                  const group = groupById.get(id);
                  const memberCount = group?.member_count ?? 0;
                  return (
                    <div key={`group-${id}`} className="min-w-0">
                      <Card
                        color="background-tint-01"
                        border="none"
                        padding={2}
                      >
                        <ContentAction
                          font="main-ui-action"
                          icon={SvgUsers}
                          title={group?.name ?? t("access.group.name", { id })}
                          description={t("access.memberCount.label", {
                            count: memberCount,
                          })}
                          rightChildren={
                            <Button
                              size="sm"
                              prominence="internal"
                              icon={SvgX}
                              onClick={() => handleRemoveGroup(id)}
                              type="button"
                            />
                          }
                          padding={0}
                        />
                      </Card>
                    </div>
                  );
                })}
              </div>
            )}

            <InputDivider />

            {selectedAgentIds.length > 0 ? (
              <div className="grid grid-cols-2 gap-1 w-full">
                {selectedAgentIds.map((id) => {
                  const agent = agentMap.get(id);
                  return (
                    <div key={`agent-${id}`} className="min-w-0">
                      <Card
                        color="background-tint-01"
                        border="none"
                        padding={2}
                      >
                        <ContentAction
                          font="main-ui-action"
                          icon={
                            agent
                              ? () => <AgentAvatar agent={agent} size={20} />
                              : SvgSparkle
                          }
                          title={agent?.name ?? t("access.agent.name", { id })}
                          description={t("access.agentOption.description")}
                          rightChildren={
                            <Button
                              size="sm"
                              prominence="internal"
                              icon={SvgX}
                              onClick={() => handleRemoveAgent(id)}
                              type="button"
                            />
                          }
                          padding={0}
                        />
                      </Card>
                    </div>
                  );
                })}
              </div>
            ) : (
              <div className="w-full p-2">
                <Content
                  font="main-ui-action"
                  icon={SvgOnyxOctagon}
                  title={t("access.noAgents.title")}
                  description={t("access.noAgents.description")}
                />
              </div>
            )}
          </Section>
        </Card>
      )}
    </div>
  );
}

// ─── RefetchButton ──────────────────────────────────────────────────

/**
 * Manages an AbortController so that clicking the button cancels any
 * in-flight fetch before starting a new one. Also aborts on unmount.
 */
interface RefetchButtonProps {
  onRefetch: (signal: AbortSignal) => Promise<void> | void;
}
export function RefetchButton({ onRefetch }: RefetchButtonProps) {
  const t = useTranslations("admin.languageModels.modals");
  const abortRef = useRef<AbortController | null>(null);
  const [isFetching, setIsFetching] = useState(false);

  useEffect(() => {
    return () => abortRef.current?.abort();
  }, []);

  return (
    <Button
      prominence="tertiary"
      // The Models header's buttons share one size.
      size="md"
      icon={isFetching ? IconLoader : SvgRefreshCw}
      aria-label={t("models.refetch.label")}
      tooltip={t("models.refetch.label")}
      onClick={async () => {
        abortRef.current?.abort();
        const controller = new AbortController();
        abortRef.current = controller;
        setIsFetching(true);
        try {
          await onRefetch(controller.signal);
        } catch (err) {
          // A fetch the next click or an unmount cancelled is no error.
          if (controller.signal.aborted) return;
          if (err instanceof DOMException && err.name === "AbortError") return;
          toast.error(
            err instanceof Error ? err.message : t("models.refetch.errorToast")
          );
        } finally {
          if (!controller.signal.aborted) {
            setIsFetching(false);
          }
        }
      }}
      disabled={isFetching}
    />
  );
}

// ─── ModelsField ─────────────────────────────────────────────────────

// ─── Model metadata helpers (Nebius TokenFactory picker) ────────────────────

function formatContextSize(tokens: number | null | undefined): string {
  if (!tokens || tokens <= 0) return "";
  if (tokens >= 1_000_000) {
    const m = tokens / 1_000_000;
    return `${Number.isInteger(m) ? m : m.toFixed(1)}M`;
  }
  if (tokens >= 1000) return `${Math.round(tokens / 1000)}K`;
  return String(tokens);
}

/** Models that ship extra picker metadata (e.g. Nebius TokenFactory). Most
 *  providers do not, and the row description then has no metadata. */
function hasModelMetadata(model: ModelConfiguration): boolean {
  return (
    model.quantization != null ||
    model.country_code != null ||
    (model.supported_features?.length ?? 0) > 0
  );
}

/** Selected models first. Providers that ship rich metadata (Nebius
 *  TokenFactory) sort by id so refetches keep the order. */
function inherentOrder(models: ModelConfiguration[]): string[] {
  const sortByName = models.some((m) => hasModelMetadata(m));
  return [...models]
    .sort(
      (a, b) =>
        Number(b.is_visible) - Number(a.is_visible) ||
        (sortByName ? a.name.localeCompare(b.name) : 0)
    )
    .map((m) => m.name);
}

/** Whether a model's id or display name contains the search text. */
export function matchesModelQuery(
  query: string,
  name: string,
  displayName: string | null | undefined
): boolean {
  const needle = query.trim().toLowerCase();
  return (
    needle === "" ||
    name.toLowerCase().includes(needle) ||
    (displayName ?? "").toLowerCase().includes(needle)
  );
}

interface ModelListLayout {
  order: string[];
  sortedByName: boolean;
}

/** Rows only move when the list opens or refetches, never on a checkbox
 *  change. */
function sortedLayout(models: ModelConfiguration[]): ModelListLayout {
  return {
    order: inherentOrder(models),
    sortedByName: models.some((m) => hasModelMetadata(m)),
  };
}

/** Row description. Several ids can share one title, so the model id comes
 *  first when the title is not the id. Metadata such as
 *  "128K · 🇫🇮 · fp8 · tools, reasoning" follows when the model has any. */

function buildModelDescription(
  model: ModelConfiguration,
  displayName: string
): string | undefined {
  const id = displayName === model.name ? undefined : model.name;
  if (!hasModelMetadata(model)) return id;
  const parts: string[] = id ? [id] : [];
  const context = formatContextSize(model.max_input_tokens);
  if (context) parts.push(context);
  const flag = countryCodeToFlag(model.country_code);
  if (flag) parts.push(flag);
  if (model.quantization) parts.push(model.quantization);
  if (model.supported_features?.length) {
    parts.push(model.supported_features.join(", "));
  }
  return parts.length > 0 ? parts.join("  ·  ") : undefined;
}

/** The capabilities a model row's tags show, for the capability filter. */
function modelRowCapabilities(model: ModelConfiguration): Capability[] {
  return [
    ...(model.supports_chat !== false ? ["chat" as const] : []),
    ...(model.supports_image_input ? ["vision" as const] : []),
    ...(model.supports_decisions ? ["decision" as const] : []),
    ...(model.supports_stt ? ["stt" as const] : []),
    ...(model.supports_tts ? ["tts" as const] : []),
  ];
}

interface ModelRowProps {
  model: ModelConfiguration;
  /** The deployment roles this model holds, shown beside its title. */
  defaultRoles: ModelRoleName[];
  onToggleVisibility: (visible: boolean) => void;
  onRename: (value: string | null) => void;
  onSettingsChange: (patch: ModelSettingsPatch) => void;
}

/**
 * One chat model: its capabilities, default roles, rename and settings, on
 * the shared `SelectableModelRow`.
 */
function ModelRow({
  model,
  defaultRoles,
  onToggleVisibility,
  onRename,
  onSettingsChange,
}: ModelRowProps) {
  const t = useTranslations("admin.languageModels.modals");
  // Keeps the hover-revealed actions visible while the settings popover,
  // which is portaled outside the row, is open.
  const [settingsOpen, setSettingsOpen] = useState(false);
  const displayName = useModelDisplayName()(model);
  const description = buildModelDescription(model, displayName);
  const decisionBadge = useCapabilityBadge("decision");
  const visionBadge = useCapabilityBadge("vision");
  const chatBadge = useCapabilityBadge("chat");
  const sttBadge = useCapabilityBadge("stt");
  const ttsBadge = useCapabilityBadge("tts");
  const modelTypeBadges: BadgeProps[] = [
    ...(model.supports_chat !== false ? [chatBadge] : []),
    ...(model.supports_image_input ? [visionBadge] : []),
    ...(model.supports_decisions
      ? [
          {
            ...decisionBadge,
            tooltip: t(
              model.supports_chat === false
                ? "models.row.decisionTag.decisionOnly"
                : "models.row.decisionTag.chatAndDecision"
            ),
          },
        ]
      : []),
    ...(model.supports_stt ? [sttBadge] : []),
    ...(model.supports_tts ? [ttsBadge] : []),
  ];
  const roleBadges = useDefaultRoleBadges(defaultRoles);
  return (
    <SelectableModelRow
      checked={model.is_visible}
      onCheckedChange={onToggleVisibility}
      title={displayName}
      description={description}
      badge={roleBadges}
      tags={modelTypeBadges}
      hoverGroup="model-row"
      interaction={settingsOpen ? "hover" : "rest"}
      rightChildren={
        <OpalSection
          flexDirection="row"
          width="fit"
          height="auto"
          alignItems="start"
          gap={1}
        >
          <Hoverable.Item group="model-row" variant="appear-on-hover">
            <OpalSection flexDirection="row" width="fit" height="auto" gap={1}>
              {model.supports_chat !== false && (
                <ModelSettingsPopover
                  model={model}
                  onChange={onSettingsChange}
                  onOpenChange={setSettingsOpen}
                />
              )}
            </OpalSection>
          </Hoverable.Item>
        </OpalSection>
      }
      onRename={onRename}
      renameTooltip={t("models.row.renameButton.tooltip")}
      modelName={model.name}
    />
  );
}

interface ImageModelRowProps {
  model: ImageGenerationProviderModel;
  checked: boolean;
  /** The name shown, with any staged rename. */
  title: string;
  /** The deployment roles this model holds, shown beside its title. */
  defaultRoles: ModelRoleName[];
  onToggle: (connect: boolean) => void;
  onRename: (value: string | null) => void;
}

/** One image model, laid out like a chat model's `ModelRow`. */
function ImageModelRow({
  model,
  checked,
  title,
  defaultRoles,
  onToggle,
  onRename,
}: ImageModelRowProps) {
  const t = useTranslations("admin.languageModels.modals");
  const imageBadge = useCapabilityBadge("image");
  const roleBadges = useDefaultRoleBadges(defaultRoles);

  return (
    <SelectableModelRow
      checked={checked}
      onCheckedChange={onToggle}
      title={title}
      description={title === model.name ? undefined : model.name}
      badge={roleBadges}
      tags={[imageBadge]}
      hoverGroup="image-model-row"
      onRename={onRename}
      renameTooltip={t("models.row.renameButton.tooltip")}
      modelName={model.name}
    />
  );
}

/**
 * The image models the Models list shows for the modal's provider: the
 * recommended ones and any already connected. A new provider gets the
 * catalog's.
 */
function useListedImageModels(): ImageGenerationProviderModel[] {
  const { values } = useFormikContext<BaseLLMFormValues>();
  const providerName = useContext(ProviderNameContext);
  const enabled = useContext(PurposeContext) === "chat";
  const models = useModalImageModels(values.id, providerName, enabled) ?? [];
  return models.filter(
    (model) => model.is_recommended || model.image_provider_id !== null
  );
}

/**
 * Stages image model changes in the form (`image_model_changes`), which the
 * provider save sends with it. A rename stays staged while the model is off
 * and saves only once the model is connected.
 */
function useImageModelStaging() {
  const { values, setValues } = useFormikContext<BaseLLMFormValues>();
  const changes = values.image_model_changes ?? {};

  const isChecked = (model: ImageGenerationProviderModel) =>
    changes[model.name]?.connect ?? model.image_provider_id !== null;

  /** A change back to what is saved drops it, and no staged change leaves
   *  the field out, so the form is pristine again. */
  function stage(
    updates: {
      model: ImageGenerationProviderModel;
      connect?: boolean;
      customDisplayName?: string | null;
    }[]
  ) {
    const next = { ...changes };
    for (const update of updates) {
      const { model } = update;
      const previous = next[model.name];
      const isConnected = model.image_provider_id !== null;
      const connect = update.connect ?? previous?.connect ?? isConnected;
      const rawName =
        "customDisplayName" in update
          ? update.customDisplayName
          : previous?.customDisplayName;
      // The saved name, as the listing shows it, is no change.
      const customDisplayName =
        rawName === undefined ||
        (rawName ?? model.name) === (model.display_name || model.name)
          ? undefined
          : rawName;
      delete next[model.name];
      if (connect !== isConnected || customDisplayName !== undefined) {
        next[model.name] = {
          connect,
          ...(customDisplayName !== undefined && { customDisplayName }),
        };
      }
    }
    const { image_model_changes: _changes, ...others } = values;
    void setValues(
      Object.keys(next).length === 0
        ? others
        : { ...others, image_model_changes: next }
    );
  }

  return { changes, isChecked, stage };
}

/** The name an image model's row shows, with any staged rename. */
function imageModelTitle(
  model: ImageGenerationProviderModel,
  changes: Record<string, ImageModelChange>
): string {
  const staged = changes[model.name]?.customDisplayName;
  if (staged === undefined) return model.display_name || model.name;
  return staged ?? model.name;
}

interface ImageModelRowsProps {
  models: ImageGenerationProviderModel[];
}

/**
 * The roles each of the modal's saved models holds, by model name. Image
 * models hold only the image generation role, so `image` picks which side.
 */
function useModelRoles(): (
  modelName: string,
  image: boolean
) => ModelRoleName[] {
  const { values } = useFormikContext<BaseLLMFormValues>();
  const currentDefaults = useCurrentDefaults();
  return (modelName, image) =>
    values.id == null
      ? []
      : currentDefaults
          .filter(
            (current) =>
              current.providerId === values.id &&
              current.modelName === modelName &&
              (current.role === "image_generation") === image
          )
          .map((current) => current.role);
}

/** The image models' rows in the Models list, after the chat models. */
function ImageModelRows({ models }: ImageModelRowsProps) {
  const { changes, isChecked, stage } = useImageModelStaging();
  const rolesOf = useModelRoles();
  return (
    <>
      {models.map((model) => (
        <ImageModelRow
          key={model.name}
          model={model}
          checked={isChecked(model)}
          title={imageModelTitle(model, changes)}
          defaultRoles={rolesOf(model.name, true)}
          onToggle={(connect) => stage([{ model, connect }])}
          onRename={(value) => stage([{ model, customDisplayName: value }])}
        />
      ))}
    </>
  );
}

export interface AddModelInputProps {
  /** Names already listed; the button stays off for one of them. */
  existingNames: readonly string[];
  onAdd: (modelName: string) => void;
}

/** A Models card's footer field that adds a model by name. */
export function AddModelInput({ existingNames, onAdd }: AddModelInputProps) {
  const t = useTranslations("admin.languageModels.modals");
  const [newModelName, setNewModelName] = useState("");
  const trimmed = newModelName.trim();
  const canAdd = trimmed !== "" && !existingNames.includes(trimmed);

  function add() {
    if (!canAdd) return;
    onAdd(trimmed);
    setNewModelName("");
  }

  return (
    <Section flexDirection="row" gap={2}>
      <div className="flex-1">
        <InputTypeIn
          placeholder={t("models.addModelInput.placeholder")}
          value={newModelName}
          onChange={(e) => setNewModelName(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && trimmed) {
              e.preventDefault();
              add();
            }
          }}
        />
      </div>
      <Button
        prominence="secondary"
        icon={SvgPlusCircle}
        type="button"
        disabled={!canAdd}
        onClick={add}
      >
        {t("models.addModelButton.label")}
      </Button>
    </Section>
  );
}

export interface ModelSelectionFieldProps {
  shouldShowAutoUpdateToggle: boolean;
  /** Fetches the provider's models, which the list merges in (keeping the
   *  admin's edits) unless the fetch was cancelled. */
  onRefetch?: (signal: AbortSignal) => Promise<ModelConfiguration[]>;
  /** Called when the user adds a custom model by name. Enables the "Add Model" input. */
  onAddModel?: (modelName: string) => void;
  /** Overrides the empty-state copy shown when no models are loaded. */
  emptyMessage?: string;
}
export function ModelSelectionField({
  shouldShowAutoUpdateToggle,
  onRefetch,
  onAddModel,
  emptyMessage,
}: ModelSelectionFieldProps) {
  const t = useTranslations("admin.languageModels.modals");
  const formikProps = useFormikContext<BaseLLMFormValues>();
  const purpose = useContext(PurposeContext);
  const resolveDisplayName = useModelDisplayName();
  const [query, setQuery] = useState("");
  const models = formikProps.values.model_configurations;
  const [layout, setLayout] = useState<ModelListLayout | null>(null);
  // Models the admin types in stay where they appear; a refetch re-sorts.
  const [typedNames, setTypedNames] = useState<Set<string>>(new Set());
  useEffect(() => {
    if (models.length === 0) return;
    const known = new Set(layout?.order);
    if (
      layout === null ||
      layout.sortedByName !== models.some((m) => hasModelMetadata(m)) ||
      models.some((m) => !known.has(m.name) && !typedNames.has(m.name))
    ) {
      setLayout(sortedLayout(models));
    }
  }, [models, layout, typedNames]);

  const addModel =
    onAddModel &&
    ((name: string) => {
      setTypedNames((prev) => new Set(prev).add(name));
      onAddModel(name);
    });

  const refetch =
    onRefetch &&
    (async (signal: AbortSignal) => {
      const fetched = await onRefetch(signal);
      if (signal.aborted) return;
      // A functional update, so edits made while the fetch ran survive.
      void formikProps.setValues(withFetchedModels(fetched, purpose));
    });

  useEffect(() => {
    // A chat model tests the connection best; a provider with none tests
    // with its first selected model (decision or voice).
    const selected = models.filter((model) => model.is_visible);
    const testModel = (
      selected.find((model) => model.supports_chat !== false) ?? selected[0]
    )?.name;
    if (testModel !== formikProps.values.test_model_name) {
      formikProps.setFieldValue("test_model_name", testModel);
    }
  }, [models, formikProps.setFieldValue, formikProps.values.test_model_name]);

  function setVisibility(modelName: string, visible: boolean) {
    const updated = models.map((m) =>
      m.name === modelName ? { ...m, is_visible: visible } : m
    );
    formikProps.setFieldValue("model_configurations", updated);
  }

  function setModelSettings(modelName: string, patch: ModelSettingsPatch) {
    const updated = models.map((m) =>
      m.name === modelName ? { ...m, ...patch } : m
    );
    formikProps.setFieldValue("model_configurations", updated);
  }

  // A cleared name is null, as the API sends it, so clearing a new name is
  // not a change.
  function setCustomDisplayName(modelName: string, value: string | null) {
    const updated = models.map((m) => {
      if (m.name !== modelName) return m;
      const renamed = { ...m, custom_display_name: value || null };
      return { ...renamed, effectiveDisplayName: resolveDisplayName(renamed) };
    });
    formikProps.setFieldValue("model_configurations", updated);
  }

  const imageModels = useListedImageModels();
  const rolesOf = useModelRoles();
  const imageStaging = useImageModelStaging();
  const hasAnyModel = models.length > 0 || imageModels.length > 0;
  // Image rows show only the image tag.
  const capabilityFilter = useModelCapabilityFilter([
    ...models.map(modelRowCapabilities),
    ...imageModels.map((): Capability[] => ["image"]),
  ]);
  const isShown = (m: (typeof models)[number]) =>
    matchesModelQuery(query, m.name, resolveDisplayName(m)) &&
    capabilityFilter.shows(modelRowCapabilities(m));
  const isImageShown = (m: ImageGenerationProviderModel) =>
    matchesModelQuery(
      query,
      m.name,
      imageModelTitle(m, imageStaging.changes)
    ) && capabilityFilter.shows(["image"]);
  // Select All acts only on the rows the search and the filter show.
  const shownTextModels = models.filter(isShown);
  const shownImageModels = imageModels.filter(isImageShown);
  const allSelected =
    shownTextModels.length + shownImageModels.length > 0 &&
    shownTextModels.every((m) => m.is_visible) &&
    shownImageModels.every((m) => imageStaging.isChecked(m));

  function handleToggleSelectAll() {
    const nextVisible = !allSelected;
    // Staging replaces the form values, so it runs before the field update.
    imageStaging.stage(
      shownImageModels.map((model) => ({ model, connect: nextVisible }))
    );
    const updated = models.map((m) =>
      isShown(m) ? { ...m, is_visible: nextVisible } : m
    );
    formikProps.setFieldValue("model_configurations", updated);
  }

  const { order } = layout ?? sortedLayout(models);
  const byName = new Map(models.map((m) => [m.name, m]));
  const ordered = order.flatMap((name) => byName.get(name) ?? []);
  // Models added since the last re-sort, e.g. a custom model.
  const known = new Set(order);
  const added = models.filter((m) => !known.has(m.name));
  const shownModels = [...ordered, ...added].filter(isShown);

  return (
    <>
      <ModelsCard
        title={t("models.field.title")}
        description={t("models.field.description")}
        actions={
          <Section flexDirection="row" gap={0}>
            <Button
              disabled={!hasAnyModel}
              prominence="tertiary"
              size="md"
              onClick={handleToggleSelectAll}
            >
              {allSelected
                ? t("models.deselectAllButton.label")
                : t("models.selectAllButton.label")}
            </Button>
            {refetch && <RefetchButton onRefetch={refetch} />}
            {capabilityFilter.button}
          </Section>
        }
        query={query}
        onQueryChange={setQuery}
        hasModels={hasAnyModel}
        hasMatches={shownModels.length > 0 || shownImageModels.length > 0}
        emptyDescription={emptyMessage}
        footer={
          <>
            {addModel && (
              <AddModelInput
                existingNames={models.map((m) => m.name)}
                onAdd={addModel}
              />
            )}

            {shouldShowAutoUpdateToggle && (
              <InputHorizontal
                title={t("models.autoUpdate.title")}
                description={t("models.autoUpdate.description")}
                withLabel
              >
                <InputSwitch
                  checked={formikProps.values.is_auto_mode}
                  onCheckedChange={(checked) =>
                    formikProps.setFieldValue("is_auto_mode", checked)
                  }
                />
              </InputHorizontal>
            )}
          </>
        }
      >
        {shownModels.map((model) => (
          <ModelRow
            key={model.name}
            model={model}
            onToggleVisibility={(visible) => setVisibility(model.name, visible)}
            onRename={(value) => setCustomDisplayName(model.name, value)}
            onSettingsChange={(patch) => setModelSettings(model.name, patch)}
            defaultRoles={rolesOf(model.name, false)}
          />
        ))}
        <ImageModelRows models={shownImageModels} />
      </ModelsCard>
    </>
  );
}

// ─── ModalWrapper ─────────────────────────────────────────────────────

export interface ModalWrapperProps<
  T extends BaseLLMFormValues = BaseLLMFormValues,
> {
  providerName: string;
  llmProvider?: LLMProviderView;
  onClose: () => void;
  initialValues: T;
  validationSchema: FormikConfig<T>["validationSchema"];
  onSubmit: FormikConfig<T>["onSubmit"];
  children: React.ReactNode;
  description?: string;
  /** The section the row serves. The title names the provider's product for
   *  it (e.g. OpenAI's Whisper & TTS for voice), and only a chat row offers
   *  image models. @default "chat" */
  purpose?: LLMProviderPurpose;
}
export function ModalWrapper<T extends BaseLLMFormValues = BaseLLMFormValues>({
  providerName,
  llmProvider,
  onClose,
  initialValues,
  validationSchema,
  onSubmit,
  children,
  description,
  purpose = "chat",
}: ModalWrapperProps<T>) {
  const t = useTranslations("admin.languageModels");
  const currentDefaults = useCurrentDefaults();
  const imageModels = useModalImageModels(
    llmProvider?.id,
    providerName,
    purpose === "chat"
  );
  const confirmModal = useCreateModal();
  // A save waiting for its defaults to be chosen, with what it touches.
  const [pending, setPending] = useState<{
    values: T;
    helpers: FormikHelpers<T>;
    affected: CurrentDefault[];
  } | null>(null);
  const [choices, setChoices] = useState<DefaultChoices>({});
  const [isConfirming, setIsConfirming] = useState(false);
  // The form starts from the saved models merged with the provider's known
  // ones, so an edit waits for the known list: a model added to the catalog
  // later (e.g. a voice model) must be in the form when it mounts.
  const { isLoading: knownModelsLoading } =
    useWellKnownLLMProvider(providerName);
  // Only the first response gates the form: an SWR retry after an error
  // must not unmount it and drop what the admin typed.
  const [catalogSettled, setCatalogSettled] = useState(false);
  if (!knownModelsLoading && !catalogSettled) setCatalogSettled(true);

  const stagedImageChanges = pending?.values.image_model_changes ?? {};
  const disconnecting = new Set(
    Object.entries(stagedImageChanges)
      .filter(([, change]) => !change.connect)
      .map(([name]) => name)
  );
  // A model the save connects can take over the image default it frees.
  const connecting = (imageModels ?? []).filter(
    (m) =>
      m.image_provider_id === null &&
      stagedImageChanges[m.name]?.connect === true
  );
  const { candidates, ready: candidatesReady } = useDefaultCandidates({
    override:
      llmProvider && pending
        ? {
            ...llmProvider,
            model_configurations: pending.values.model_configurations,
          }
        : undefined,
    disconnecting,
    connecting,
  });

  /** The defaults a save takes from their models: a chat-side default whose
   *  model it unchecks, or the image default whose model it disconnects. */
  function affectedBy(values: T): CurrentDefault[] {
    if (!llmProvider) return [];
    const wasChecked = new Set(
      initialValues.model_configurations
        .filter((m) => m.is_visible)
        .map((m) => m.name)
    );
    const isChecked = new Set(
      values.model_configurations.filter((m) => m.is_visible).map((m) => m.name)
    );
    return currentDefaults.filter(
      (current) =>
        current.providerId === llmProvider.id &&
        (current.role === "image_generation"
          ? values.image_model_changes?.[current.modelName]?.connect === false
          : wasChecked.has(current.modelName) &&
            !isChecked.has(current.modelName))
    );
  }

  const handleSubmit: FormikConfig<T>["onSubmit"] = (values, helpers) => {
    const affected = affectedBy(values);
    if (affected.length > 0) {
      setChoices({});
      setPending({ values, helpers, affected });
      confirmModal.toggle(true);
      helpers.setSubmitting(false);
      return;
    }
    return onSubmit(values, helpers);
  };

  /** Closing the confirmation returns to the provider modal, as it was. */
  function closeConfirmation() {
    confirmModal.toggle(false);
    setPending(null);
  }

  async function handleConfirm() {
    if (!pending) return;
    const defaultChanges = buildDefaultChanges(
      pending.affected,
      candidates,
      choices
    );
    setIsConfirming(true);
    try {
      await onSubmit(
        { ...pending.values, default_changes: defaultChanges },
        pending.helpers
      );
    } finally {
      setIsConfirming(false);
      confirmModal.toggle(false);
      setPending(null);
    }
  }

  // Every form starts from the known models, so a new provider waits too.
  if (knownModelsLoading && !catalogSettled) {
    return (
      <ModalWrapperLoading
        providerName={providerName}
        llmProvider={llmProvider}
        purpose={purpose}
        description={description}
        onClose={onClose}
      />
    );
  }

  return (
    <Formik
      initialValues={initialValues}
      validationSchema={validationSchema}
      validateOnMount
      onSubmit={handleSubmit}
    >
      {() => (
        <ModalWrapperInner
          providerName={providerName}
          llmProvider={llmProvider}
          onClose={onClose}
          modelConfigurations={initialValues.model_configurations}
          description={description}
          purpose={purpose}
          // Opened from inside the provider modal, the confirmation slides
          // in over it, and Cancel slides back to it.
          nested={
            <confirmModal.Provider>
              <Modal
                open
                // Cancel, the X and Escape return to the provider modal, as
                // it was.
                onOpenChange={(open) => !open && closeConfirmation()}
              >
                <Modal.Content width="md">
                  <Modal.Header
                    icon={SvgArrowExchange}
                    title={t("defaultChanges.title")}
                    description={t("defaultChanges.description")}
                    onClose={closeConfirmation}
                  />
                  <Modal.Body alignItems="stretch">
                    {pending && (
                      <DefaultChoiceRows
                        affected={pending.affected}
                        candidates={candidates}
                        choices={choices}
                        onChange={(role, choice) =>
                          setChoices((prev) => ({ ...prev, [role]: choice }))
                        }
                      />
                    )}
                  </Modal.Body>
                  <Modal.Footer>
                    <Button
                      prominence="secondary"
                      icon={SvgChevronLeft}
                      onClick={closeConfirmation}
                    >
                      {t("defaultChanges.back")}
                    </Button>
                    <Button
                      disabled={
                        isConfirming ||
                        !pending ||
                        !candidatesReady ||
                        !choicesComplete(pending.affected, candidates, choices)
                      }
                      onClick={() => void handleConfirm()}
                    >
                      {t("defaultChanges.confirm")}
                    </Button>
                  </Modal.Footer>
                </Modal.Content>
              </Modal>
            </confirmModal.Provider>
          }
        >
          {children}
        </ModalWrapperInner>
      )}
    </Formik>
  );
}

/** The icon, title and description a provider modal's header shows. */
function useModalHeading(
  providerName: string,
  llmProvider: LLMProviderView | undefined,
  purpose: LLMProviderPurpose,
  descriptionOverride: string | undefined
) {
  const t = useTranslations("admin.languageModels.modals");
  const providerEntry = getProvider(providerName);
  const { companyName: providerDisplayName, productName: entryProductName } =
    useProviderNames()(providerEntry);
  const providerProductName = sectionProductName(
    providerEntry,
    entryProductName,
    purpose
  );
  const title = llmProvider
    ? markdown(
        t("setup.title.configure", {
          provider: llmProvider.name ?? providerProductName,
        })
      )
    : t("setup.title.create", { product: providerProductName });
  const description =
    descriptionOverride ??
    t("setup.description", {
      company: providerDisplayName,
      product: providerProductName,
    });
  return { providerIcon: providerEntry.icon, title, description };
}

interface ModalWrapperLoadingProps {
  providerName: string;
  llmProvider: LLMProviderView | undefined;
  purpose: LLMProviderPurpose;
  description: string | undefined;
  onClose: () => void;
}

/** The provider modal while the provider's known models load: its header,
 *  a loader, and a way out. */
function ModalWrapperLoading({
  providerName,
  llmProvider,
  purpose,
  description: descriptionOverride,
  onClose,
}: ModalWrapperLoadingProps) {
  const { providerIcon, title, description } = useModalHeading(
    providerName,
    llmProvider,
    purpose,
    descriptionOverride
  );
  return (
    <Modal open onOpenChange={onClose}>
      <Modal.Content width="lg" height="lg">
        <Modal.Header
          icon={providerIcon}
          moreIcon1={SvgArrowExchange}
          moreIcon2={SvgOnyxLogo}
          title={title}
          description={description}
          onClose={onClose}
        />
        <Modal.Body padding={2} gap={0}>
          <PageLoader />
        </Modal.Body>
      </Modal.Content>
    </Modal>
  );
}

interface ModalWrapperInnerProps {
  providerName: string;
  llmProvider?: LLMProviderView;
  onClose: () => void;
  modelConfigurations?: ModelConfiguration[];
  children: React.ReactNode;
  description?: string;
  purpose: LLMProviderPurpose;
  /** A modal opened from this one, e.g. a confirmation; it stacks above. */
  nested?: React.ReactNode;
}
function ModalWrapperInner({
  providerName,
  llmProvider,
  onClose,
  modelConfigurations,
  children,
  description: descriptionOverride,
  purpose,
  nested,
}: ModalWrapperInnerProps) {
  const t = useTranslations("admin.languageModels.modals");
  const {
    isValid,
    errors,
    dirty,
    isSubmitting,
    status,
    setFieldValue,
    values,
  } = useFormikContext<BaseLLMFormValues>();
  const imageModels = useModalImageModels(
    llmProvider?.id,
    providerName,
    purpose === "chat"
  );
  // A save needs at least one model checked, counting the staged image
  // changes.
  const hasChatModel = values.model_configurations.some((m) => m.is_visible);
  const hasImageModel = (imageModels ?? []).some(
    (m) =>
      values.image_model_changes?.[m.name]?.connect ??
      m.image_provider_id !== null
  );
  const hasModel = hasChatModel || hasImageModel;
  // Without a chat model there is nothing to test with, so the derived test
  // model does not block an image-only provider.
  const formValid = hasChatModel
    ? isValid
    : Object.keys(errors).every((key) => key === "test_model_name");

  // When SWR resolves after mount, populate model_configurations if still
  // empty. test_model_name is then derived automatically by
  // ModelSelectionField's useEffect.
  useEffect(() => {
    if (
      modelConfigurations &&
      modelConfigurations.length > 0 &&
      values.model_configurations.length === 0
    ) {
      setFieldValue("model_configurations", modelConfigurations);
    }
  }, [modelConfigurations, setFieldValue, values.model_configurations]);

  const isTesting = status?.isTesting === true;
  const busy = isTesting || isSubmitting;

  // A provider with thousands of models saves in seconds, not instantly, so
  // a long-running submit says so instead of looking stuck.
  const [saveIsSlow, setSaveIsSlow] = useState(false);
  useEffect(() => {
    if (!isSubmitting) {
      setSaveIsSlow(false);
      return;
    }
    const handle = setTimeout(() => setSaveIsSlow(true), SLOW_SAVE_NOTICE_MS);
    return () => clearTimeout(handle);
  }, [isSubmitting]);

  const disabledTooltip = busy
    ? undefined
    : !hasModel
      ? purpose === "chat"
        ? t("setup.submitButton.noModelsTooltip")
        : t("setup.submitButton.noModelSelectedTooltip")
      : !formValid
        ? t("setup.submitButton.invalidTooltip")
        : !dirty
          ? t("setup.submitButton.pristineTooltip")
          : undefined;

  const { providerIcon, title, description } = useModalHeading(
    providerName,
    llmProvider,
    purpose,
    descriptionOverride
  );

  return (
    <Modal open onOpenChange={onClose}>
      <Modal.Content width="lg" height="lg">
        <Form className="flex flex-col h-full min-h-0">
          <Modal.Header
            icon={providerIcon}
            moreIcon1={SvgArrowExchange}
            moreIcon2={SvgOnyxLogo}
            title={title}
            description={description}
            onClose={onClose}
          />
          <Modal.Body padding={2} gap={0}>
            <ProviderNameContext.Provider value={providerName}>
              <PurposeContext.Provider value={purpose}>
                {children}
              </PurposeContext.Provider>
            </ProviderNameContext.Provider>
          </Modal.Body>
          <Modal.Footer>
            {saveIsSlow && (
              <Text font="secondary-body" color="text-03">
                {t("setup.slowSave.text")}
              </Text>
            )}
            <Button prominence="secondary" onClick={onClose} type="button">
              {t("setup.cancelButton.label")}
            </Button>
            <Button
              disabled={!hasModel || !formValid || !dirty || busy}
              type="submit"
              icon={busy ? IconLoader : undefined}
              tooltip={disabledTooltip}
            >
              {llmProvider
                ? t("setup.updateButton.label")
                : t("setup.connectButton.label")}
            </Button>
          </Modal.Footer>
        </Form>
        {nested}
      </Modal.Content>
    </Modal>
  );
}
