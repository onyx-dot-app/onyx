"use client";

import { modelTitle } from "@/lib/languageModels/names";
import { IconLoader } from "@opal/loaders";
import isEqual from "lodash/isEqual";
import { useProviderImageModels } from "@/lib/imageGeneration/hooks";
import type { ImageGenerationProviderModel } from "@/lib/imageGeneration/types";
import { isSelectedImageModel } from "@/lib/imageGeneration/utils";
import React, {
  createContext,
  useCallback,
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
import { useTimeout } from "@opal/hooks";
import { useTierAtLeast } from "@/lib/tiers/hooks";
import { Tier } from "@/lib/tiers/types";
import { useAgents } from "@/lib/agents/hooks";
import { useUserGroups } from "@/lib/hooks";
import type {
  LLMProviderPurpose,
  LLMProviderView,
  ModelConfiguration,
  WellKnownLLMProviderDescriptor,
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
  withMissingModels,
  modelSection,
  type ImageModelCandidate,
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
import {
  getProvider,
  holdsAllModels,
  sectionProductName,
} from "@/lib/languageModels/utils";
import { useWellKnownLLMProvider } from "@/lib/languageModels/hooks";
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

export interface TargetUriFieldProps {
  /** Formik field name. @default "target_uri" */
  name?: string;
  /** @default "Target URI" */
  title?: string | RichStr;
  subDescription: string | RichStr;
  placeholder: string;
}

/** An Azure endpoint URL (Azure OpenAI, Azure Speech). */
export function TargetUriField({
  name = "target_uri",
  title,
  subDescription,
  placeholder,
}: TargetUriFieldProps) {
  const t = useTranslations("admin.languageModels.modals");
  return (
    <InputPadder>
      <InputVertical
        withLabel={name}
        title={title ?? t("setup.targetUriField.title")}
        subDescription={subDescription}
      >
        <InputTypeInField name={name} placeholder={placeholder} aria-required />
      </InputVertical>
    </InputPadder>
  );
}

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

  const selectedKeys = new Set([
    ...selectedGroupIds.map((id) => `${GROUP_PREFIX}${id}`),
    ...selectedAgentIds.map((id) => `${AGENT_PREFIX}${id}`),
  ]);

  const availableOptions = [...groupOptions, ...agentOptions].filter(
    (opt) => !selectedKeys.has(opt.value)
  );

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

/**
 * Manages an AbortController so that clicking the button cancels any
 * in-flight fetch before starting a new one. Also aborts on unmount.
 */
interface RefetchButtonProps {
  onRefetch: (signal: AbortSignal) => Promise<void> | void;
  label: string | RichStr;
}
export function RefetchButton({ onRefetch, label }: RefetchButtonProps) {
  const t = useTranslations("admin.languageModels.modals");
  const abortRef = useRef<AbortController | null>(null);
  const [isFetching, setIsFetching] = useState(false);

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- aborts the in-flight model fetch on unmount
  useEffect(() => {
    return () => abortRef.current?.abort();
  }, []);

  return (
    <Button
      prominence="tertiary"
      size="md"
      icon={isFetching ? IconLoader : SvgRefreshCw}
      onClick={async () => {
        abortRef.current?.abort();
        const controller = new AbortController();
        abortRef.current = controller;
        setIsFetching(true);
        try {
          await onRefetch(controller.signal);
        } catch (err) {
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
    >
      {label}
    </Button>
  );
}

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
/** What a row's description reads: a chat model, or an image model, which
 *  has no metadata. */
type DescribedModel = Pick<ModelConfiguration, "name" | "base_model"> &
  Partial<
    Pick<
      ModelConfiguration,
      | "max_input_tokens"
      | "quantization"
      | "country_code"
      | "supported_features"
    >
  >;

function hasModelMetadata(model: DescribedModel): boolean {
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
        Number(b.is_enabled) - Number(a.is_enabled) ||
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
  model: DescribedModel,
  displayName: string
): string | undefined {
  const id = displayName === model.name ? undefined : model.name;
  // An aliased deployment shows the model behind it.
  const baseModel =
    model.base_model && model.base_model !== model.name
      ? model.base_model
      : undefined;
  const parts: string[] = [id, baseModel].filter(
    (part): part is string => !!part
  );
  if (!hasModelMetadata(model)) {
    return parts.length > 0 ? parts.join("  ·  ") : undefined;
  }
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
  // Each takes the model's name, so the list passes the same handlers to
  // every row and a row re-renders only when its own model changes.
  onToggleEnabled: (modelName: string, enabled: boolean) => void;
  onRename: (modelName: string, value: string | null) => void;
  onSettingsChange: (modelName: string, patch: ModelSettingsPatch) => void;
}

/**
 * One chat model: its capabilities, default roles, rename and settings, on
 * the shared `SelectableModelRow`.
 */
const ModelRow = React.memo(function ModelRow({
  model,
  defaultRoles,
  onToggleEnabled,
  onRename,
  onSettingsChange,
}: ModelRowProps) {
  const t = useTranslations("admin.languageModels.modals");
  // Keeps the hover-revealed actions visible while the settings popover,
  // which is portaled outside the row, is open.
  const [settingsOpen, setSettingsOpen] = useState(false);
  const displayName = modelTitle(model);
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
      checked={model.is_enabled}
      onCheckedChange={(enabled) => onToggleEnabled(model.name, enabled)}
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
                  onChange={(patch) => onSettingsChange(model.name, patch)}
                  onOpenChange={setSettingsOpen}
                />
              )}
            </OpalSection>
          </Hoverable.Item>
        </OpalSection>
      }
      onRename={(value) => onRename(model.name, value)}
      renameTooltip={t("models.row.renameButton.tooltip")}
      modelName={model.name}
    />
  );
}, sameModelRowProps);

/** A row re-renders when its model, its roles or a handler change; the
 *  roles are rebuilt each render, so they compare by content. */
function sameModelRowProps(prev: ModelRowProps, next: ModelRowProps) {
  return (
    prev.model === next.model &&
    prev.onToggleEnabled === next.onToggleEnabled &&
    prev.onRename === next.onRename &&
    prev.onSettingsChange === next.onSettingsChange &&
    prev.defaultRoles.length === next.defaultRoles.length &&
    prev.defaultRoles.every((role, i) => role === next.defaultRoles[i])
  );
}

interface ImageModelRowProps {
  model: ImageGenerationProviderModel;
  checked: boolean;
  /** The name shown, with any staged rename. */
  title: string;
  /** The deployment roles this model holds, shown beside its title. */
  defaultRoles: ModelRoleName[];
  onToggle: (isEnabled: boolean) => void;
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
      description={buildModelDescription(model, title)}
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
 * recommended ones and any saved as image models. A new provider gets the
 * catalog's.
 */
function useListedImageModels(
  providerId: number | undefined,
  candidates: ImageModelCandidate[] | undefined
): ImageGenerationProviderModel[] {
  const providerName = useContext(ProviderNameContext);
  const enabled = useContext(PurposeContext) === "chat";
  const models = useModalImageModels(providerId, providerName, enabled) ?? [];
  const listed = models.filter(
    (model) => model.is_recommended || model.supports_image_generation
  );
  const listedNames = new Set(listed.map((model) => model.name));
  const candidateByName = new Map(
    (enabled ? (candidates ?? []) : []).map((c) => [c.name, c])
  );
  // A fetch names the model behind each deployment it lists, saved or not.
  // Image deployments a fetch or a typed name found (Azure), with no row yet.
  return [
    ...listed.map((model) => {
      const candidate = candidateByName.get(model.name);
      return candidate ? { ...model, base_model: candidate.base_model } : model;
    }),
    ...(enabled ? (candidates ?? []) : [])
      .filter((candidate) => !listedNames.has(candidate.name))
      .map(
        (candidate): ImageGenerationProviderModel => ({
          name: candidate.name,
          display_name: null,
          base_model: candidate.base_model,
          is_recommended: true,
          model_configuration_id: null,
          is_enabled: false,
          supports_image_generation: false,
        })
      ),
  ];
}

/**
 * Stages image model changes in the form (`image_model_changes`), which the
 * provider save sends with it. A checkbox is the model's `is_enabled`, as for
 * every other model.
 */
function imageModelStaging(
  stagedChanges: Record<string, ImageModelChange> | undefined,
  setValues: FormikHelpers<BaseLLMFormValues>["setValues"]
) {
  const changes = stagedChanges ?? {};

  const isChecked = (model: ImageGenerationProviderModel) =>
    changes[model.name]?.isEnabled ?? isSelectedImageModel(model);

  /** A change back to what is saved drops it, and no staged change leaves
   *  the field out, so the form is pristine again. */
  function stage(
    updates: {
      model: ImageGenerationProviderModel;
      isEnabled?: boolean;
      displayName?: string | null;
    }[]
  ) {
    const next = { ...changes };
    for (const update of updates) {
      const { model } = update;
      const previous = next[model.name];
      const wasEnabled = isSelectedImageModel(model);
      const isEnabled = update.isEnabled ?? previous?.isEnabled ?? wasEnabled;
      const rawName =
        "displayName" in update ? update.displayName : previous?.displayName;
      // The name the row shows now is no change.
      const displayName =
        rawName === undefined || rawName === imageModelShownName(model)
          ? undefined
          : rawName;
      delete next[model.name];
      if (isEnabled !== wasEnabled || displayName !== undefined) {
        next[model.name] = {
          isEnabled,
          ...(displayName !== undefined && { displayName }),
        };
      }
    }
    // From the form's latest values: this list does not re-render for
    // edits elsewhere in the form, so its own copy can be behind.
    void setValues((prev) => {
      const { image_model_changes: _changes, ...others } = prev;
      return Object.keys(next).length === 0
        ? others
        : { ...others, image_model_changes: next };
    });
  }

  return { changes, isChecked, stage };
}

/** The name an image model shows before any staged rename: the admin's
 *  name, else its suggested name; null shows its id. */
function imageModelShownName(
  model: ImageGenerationProviderModel
): string | null {
  return model.display_name ?? model.starter_display_name ?? null;
}

/** The name an image model's row shows, with any staged rename. */
function imageModelTitle(
  model: ImageGenerationProviderModel,
  changes: Record<string, ImageModelChange>
): string {
  const staged = changes[model.name]?.displayName;
  // A cleared rename shows the suggested name again.
  return (
    (staged === undefined ? imageModelShownName(model) : staged) ||
    model.starter_display_name ||
    model.name
  );
}

interface ImageModelRowsProps {
  models: ImageGenerationProviderModel[];
  staging: ReturnType<typeof imageModelStaging>;
  rolesOf: ReturnType<typeof useModelRoles>;
}

/**
 * The roles each of the modal's saved models holds, by model name. Image
 * models hold only the image generation role, so `image` picks which side.
 */
function useModelRoles(
  providerId: number | undefined
): (modelName: string, image: boolean) => ModelRoleName[] {
  const currentDefaults = useCurrentDefaults();
  return (modelName, image) =>
    providerId == null
      ? []
      : currentDefaults
          .filter(
            (current) =>
              current.providerId === providerId &&
              current.modelName === modelName &&
              (current.role === "image_generation") === image
          )
          .map((current) => current.role);
}

/** The image models' rows in the Models list, after the chat models. */
function ImageModelRows({ models, staging, rolesOf }: ImageModelRowsProps) {
  const { changes, isChecked, stage } = staging;
  return (
    <>
      {models.map((model) => (
        <ImageModelRow
          key={model.name}
          model={model}
          checked={isChecked(model)}
          title={imageModelTitle(model, changes)}
          defaultRoles={rolesOf(model.name, true)}
          onToggle={(isEnabled) => stage([{ model, isEnabled }])}
          onRename={(value) => stage([{ model, displayName: value }])}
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
  /** A fixed endpoint accepts one chat model, or none for an image deployment. */
  fixedChatModel?: string | null;
  shouldShowAutoUpdateToggle: boolean;
  /** Fetches the provider's models, which the list merges in (keeping the
   *  admin's edits) unless the fetch was cancelled. */
  onRefetch?: (signal: AbortSignal) => Promise<ModelConfiguration[]>;
  /** Called when the user adds a custom model by name. Enables the "Add Model" input. */
  onAddModel?: (modelName: string) => void;
  /** The empty list's line while the models cannot be fetched yet: what to
   *  enter. Once they can, the header offers Fetch models. */
  emptyMessage?: string;
  /** Overrides the card's description, e.g. to say why a fetch is off. */
  description?: string | RichStr;
}
export function ModelSelectionField(props: ModelSelectionFieldProps) {
  // Formik re-renders every reader of the form on any change, such as a
  // keystroke in the API key field. This reader is cheap; the list under it
  // is memoized on the few values it uses, so typing elsewhere skips it.
  const { values, setFieldValue, setValues } =
    useFormikContext<BaseLLMFormValues>();
  return (
    <ModelSelectionList
      {...props}
      models={
        props.fixedChatModel === undefined
          ? values.model_configurations
          : values.model_configurations.filter(
              (model) => model.name === props.fixedChatModel
            )
      }
      providerId={values.id}
      imageModelChanges={values.image_model_changes}
      imageModelCandidates={values.image_model_candidates}
      testModelName={values.test_model_name}
      isAutoMode={values.is_auto_mode}
      setFieldValue={setFieldValue}
      setValues={setValues}
    />
  );
}

interface ModelSelectionListProps extends ModelSelectionFieldProps {
  models: ModelConfiguration[];
  providerId: number | undefined;
  imageModelChanges: Record<string, ImageModelChange> | undefined;
  imageModelCandidates: ImageModelCandidate[] | undefined;
  testModelName: string | undefined;
  isAutoMode: boolean;
  setFieldValue: FormikHelpers<BaseLLMFormValues>["setFieldValue"];
  setValues: FormikHelpers<BaseLLMFormValues>["setValues"];
}

/** The Models list. It reads the form only through its props, so it must
 *  not call `useFormikContext`. */
const ModelSelectionList = React.memo(function ModelSelectionList({
  fixedChatModel,
  shouldShowAutoUpdateToggle,
  onRefetch,
  onAddModel,
  emptyMessage,
  description,
  models,
  providerId,
  imageModelChanges,
  imageModelCandidates,
  testModelName,
  isAutoMode,
  setFieldValue,
  setValues,
}: ModelSelectionListProps) {
  const t = useTranslations("admin.languageModels.modals");
  const purpose = useContext(PurposeContext);
  const providerName = useContext(ProviderNameContext);
  // The form opens before the provider's known models load.
  const { isLoading: knownModelsLoading } =
    useWellKnownLLMProvider(providerName);
  const [query, setQuery] = useState("");
  const [layout, setLayout] = useState<ModelListLayout | null>(null);
  // Models the admin types in stay where they appear; a refetch re-sorts.
  const [typedNames, setTypedNames] = useState<Set<string>>(new Set());
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- keeps display order in sync with the provider catalog and preserves manually entered model order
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
      void setValues(
        withFetchedModels(
          fetched,
          modelSection(providerName, purpose),
          imageModels
        )
      );
    });

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- writes the test model derived from the selected models into the Formik values that validation and the connection test read
  useEffect(() => {
    // A chat model tests the connection best; a provider with none tests
    // with its first selected model (decision or voice).
    const selected = models.filter((model) => model.is_enabled);
    const testModel = (
      selected.find((model) => model.supports_chat !== false) ?? selected[0]
    )?.name;
    if (testModel !== testModelName) {
      setFieldValue("test_model_name", testModel);
    }
  }, [models, setFieldValue, testModelName]);

  // Row edits update the form from its latest values, so the handlers stay
  // the same across renders and a row re-renders only for its own model.
  const updateModel = useCallback(
    (
      modelName: string,
      update: (model: ModelConfiguration) => ModelConfiguration
    ) =>
      void setValues((prev) => ({
        ...prev,
        model_configurations: prev.model_configurations.map((m) =>
          m.name === modelName ? update(m) : m
        ),
      })),
    [setValues]
  );
  const setEnabled = useCallback(
    (modelName: string, enabled: boolean) =>
      updateModel(modelName, (m) => ({ ...m, is_enabled: enabled })),
    [updateModel]
  );
  const setModelSettings = useCallback(
    (modelName: string, patch: ModelSettingsPatch) =>
      updateModel(modelName, (m) => ({ ...m, ...patch })),
    [updateModel]
  );
  // The name the model saves as; null (a cleared name) shows its own name.
  const setDisplayName = useCallback(
    (modelName: string, value: string | null) =>
      updateModel(modelName, (m) => ({ ...m, display_name: value || null })),
    [updateModel]
  );

  const imageModels = useListedImageModels(providerId, imageModelCandidates);
  const rolesOf = useModelRoles(providerId);
  const imageStaging = imageModelStaging(imageModelChanges, setValues);
  const hasAnyModel = models.length > 0 || imageModels.length > 0;
  // Image rows show only the image tag.
  const capabilityFilter = useModelCapabilityFilter([
    ...models.map(modelRowCapabilities),
    ...imageModels.map((): Capability[] => ["image"]),
  ]);
  const isShown = (m: (typeof models)[number]) =>
    matchesModelQuery(query, m.name, modelTitle(m)) &&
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
    shownTextModels.every((m) => m.is_enabled) &&
    shownImageModels.every((m) => imageStaging.isChecked(m));

  function handleToggleSelectAll() {
    const nextEnabled = !allSelected;
    // Staging replaces the form values, so it runs before the field update.
    imageStaging.stage(
      shownImageModels.map((model) => ({ model, isEnabled: nextEnabled }))
    );
    const updated = models.map((m) =>
      isShown(m) ? { ...m, is_enabled: nextEnabled } : m
    );
    setFieldValue("model_configurations", updated);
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
        description={description ?? t("models.field.description")}
        actions={
          <Section flexDirection="row" gap={0}>
            {fixedChatModel === undefined && (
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
            )}
            {refetch && (
              <RefetchButton
                onRefetch={refetch}
                label={t(
                  hasAnyModel ? "models.refetch.label" : "models.fetch.label"
                )}
              />
            )}
            {capabilityFilter.button}
          </Section>
        }
        query={query}
        onQueryChange={setQuery}
        hasModels={hasAnyModel}
        hasMatches={shownModels.length > 0 || shownImageModels.length > 0}
        loading={knownModelsLoading}
        emptyDescription={
          refetch
            ? t(
                addModel
                  ? "models.empty.fetchOrAddDescription"
                  : "models.empty.fetchDescription"
              )
            : emptyMessage
        }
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
                  checked={isAutoMode}
                  onCheckedChange={(checked) =>
                    setFieldValue("is_auto_mode", checked)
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
            onToggleEnabled={setEnabled}
            onRename={setDisplayName}
            onSettingsChange={setModelSettings}
            defaultRoles={rolesOf(model.name, false)}
          />
        ))}
        <ImageModelRows
          models={shownImageModels}
          staging={imageStaging}
          rolesOf={rolesOf}
        />
      </ModelsCard>
    </>
  );
});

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
  const [pending, setPending] = useState<{
    values: T;
    helpers: FormikHelpers<T>;
    affected: CurrentDefault[];
  } | null>(null);
  const [choices, setChoices] = useState<DefaultChoices>({});
  const [isConfirming, setIsConfirming] = useState(false);
  const heading = useModalHeading(
    providerName,
    llmProvider,
    purpose,
    description
  );

  const stagedImageChanges = pending?.values.image_model_changes ?? {};
  // Disabled in either list: the image list's change, or the chat list's
  // checkbox of a model that is also an image model.
  const deselecting = new Set([
    ...Object.entries(stagedImageChanges)
      .filter(([, change]) => !change.isEnabled)
      .map(([name]) => name),
    ...(pending?.values.model_configurations ?? [])
      .filter((m) => !m.is_enabled)
      .map((m) => m.name),
  ]);
  // A model the save selects can take over the image default it frees.
  const selecting = (imageModels ?? []).filter(
    (m) =>
      !isSelectedImageModel(m) && stagedImageChanges[m.name]?.isEnabled === true
  );
  const { candidates, ready: candidatesReady } = useDefaultCandidates({
    // A model has one is_enabled, so an image-side disable turns off its row
    // in the override too; it then cannot be its own replacement.
    override:
      llmProvider && pending
        ? {
            ...llmProvider,
            model_configurations: pending.values.model_configurations.map(
              (m) =>
                pending.values.image_model_changes?.[m.name]?.isEnabled ===
                false
                  ? { ...m, is_enabled: false }
                  : m
            ),
          }
        : undefined,
    deselecting,
    selecting,
  });

  /** The defaults a save takes from their models: every default whose model
   *  it disables, from either list. */
  function affectedBy(values: T): CurrentDefault[] {
    if (!llmProvider) return [];
    const wasChecked = new Set(
      initialValues.model_configurations
        .filter((m) => m.is_enabled)
        .map((m) => m.name)
    );
    const isChecked = new Set(
      values.model_configurations.filter((m) => m.is_enabled).map((m) => m.name)
    );
    // A model that is both a chat and an image model has one is_enabled, so
    // unchecking it in either list disables the row and every default on it.
    const disabled = (modelName: string) =>
      (wasChecked.has(modelName) && !isChecked.has(modelName)) ||
      values.image_model_changes?.[modelName]?.isEnabled === false;
    return currentDefaults.filter(
      (current) =>
        current.providerId === llmProvider.id && disabled(current.modelName)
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

  return (
    <Modal open onOpenChange={onClose}>
      <Modal.Content width="lg" height="lg">
        <Modal.Header
          icon={heading.providerIcon}
          moreIcon1={SvgArrowExchange}
          moreIcon2={SvgOnyxLogo}
          title={heading.title}
          description={heading.description}
          onClose={onClose}
        />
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
              purpose={purpose}
            >
              {children}
            </ModalWrapperInner>
          )}
        </Formik>
        <confirmModal.Provider>
          <Modal open onOpenChange={(open) => !open && closeConfirmation()}>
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
      </Modal.Content>
    </Modal>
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
  // A type's merged provider keeps the type's own name ("Zoom AI Services").
  const providerProductName = holdsAllModels(providerName, purpose)
    ? entryProductName
    : sectionProductName(providerEntry, entryProductName, purpose);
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

interface ModalWrapperInnerProps {
  providerName: string;
  llmProvider?: LLMProviderView;
  onClose: () => void;
  /** The saved models merged with the provider's known ones, as
   *  `useInitialValues` builds them on this render. */
  modelConfigurations: ModelConfiguration[];
  children: React.ReactNode;
  purpose: LLMProviderPurpose;
}

/** The provider modal's form: its body and footer. `ModalWrapper` owns the
 *  modal and its header. */
function ModalWrapperInner({
  providerName,
  llmProvider,
  onClose,
  modelConfigurations,
  children,
  purpose,
}: ModalWrapperInnerProps) {
  const t = useTranslations("admin.languageModels.modals");
  const {
    isValid,
    errors,
    initialValues,
    isSubmitting,
    submitCount,
    status,
    setValues,
    values,
  } = useFormikContext<BaseLLMFormValues>();
  const imageModels = useModalImageModels(
    llmProvider?.id,
    providerName,
    purpose === "chat"
  );
  // A save needs at least one model checked, counting the staged image
  // changes.
  const hasChatModel = values.model_configurations.some((m) => m.is_enabled);
  const hasImageModel =
    (imageModels ?? []).some(
      (m) =>
        values.image_model_changes?.[m.name]?.isEnabled ??
        isSelectedImageModel(m)
    ) ||
    (values.image_model_candidates ?? []).some(
      (candidate) => values.image_model_changes?.[candidate.name]?.isEnabled
    );
  const hasModel = hasChatModel || hasImageModel;
  // Without a chat model there is nothing to test with, so the derived test
  // model does not block an image-only provider.
  const formValid = hasChatModel
    ? isValid
    : Object.keys(errors).every((key) => key === "test_model_name");

  // The form opens before the provider's known models load. When they
  // arrive, the ones the form lacks join it without touching the admin's
  // input, and ModelSelectionField derives test_model_name from them.
  const { wellKnownLLMProvider } = useWellKnownLLMProvider(providerName);
  const mergedCatalog = useRef<WellKnownLLMProviderDescriptor | null>(null);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- merges the SWR provider catalog into the Formik values when it loads after the form mounts
  useEffect(() => {
    if (!wellKnownLLMProvider || wellKnownLLMProvider === mergedCatalog.current)
      return;
    mergedCatalog.current = wellKnownLLMProvider;
    void setValues(withMissingModels(modelConfigurations));
  }, [wellKnownLLMProvider, modelConfigurations, setValues]);
  // Known models that join after mount are not admin changes, and the test
  // model follows the selected models.
  const dirty = !isEqual(
    { ...values, test_model_name: undefined },
    {
      ...withMissingModels(modelConfigurations)(initialValues),
      test_model_name: undefined,
    }
  );

  const isTesting = status?.isTesting === true;
  const busy = isTesting || isSubmitting;

  // A provider with thousands of models saves in seconds, not instantly, so
  // a long-running submit says so instead of looking stuck.
  const [slowSubmitCount, setSlowSubmitCount] = useState<number | null>(null);
  useTimeout(
    () => setSlowSubmitCount(submitCount),
    isSubmitting ? SLOW_SAVE_NOTICE_MS : null,
    submitCount
  );
  const saveIsSlow = isSubmitting && slowSubmitCount === submitCount;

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

  return (
    <Form className="flex flex-col flex-1 min-h-0">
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
  );
}
