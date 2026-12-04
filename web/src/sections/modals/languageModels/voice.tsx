"use client";

import { useEffect, useMemo } from "react";
import { useTranslations } from "next-intl";
import { getIn, useFormikContext } from "formik";
import useSWR from "swr";
import * as Yup from "yup";
import { escapeMarkdown, markdown } from "@opal/utils";
import { InputSingleSelectField } from "@opal/form";
import { InputDivider, InputPadder, InputVertical } from "@opal/layouts";
import InputTypeInField from "@/refresh-components/form/InputTypeInField";
import PasswordInputTypeInField from "@/refresh-components/form/PasswordInputTypeInField";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import { useSettings } from "@/lib/settings/hooks";
import { getProvider } from "@/lib/languageModels/utils";
import type {
  LLMProviderView,
  ModelConfiguration,
  VoiceConfig,
  VoiceSettingsEntry,
} from "@/lib/languageModels/types";
import {
  MAX_STT_LANGUAGES,
  STT_LOCALE_PATTERN,
  maxSttLanguagesForTargetUri,
  parseSttLanguages,
  sttLanguagesToInput,
} from "@/lib/voice/utils";
import type { BaseLLMFormValues } from "@/sections/modals/languageModels/utils";

// The voice settings of a provider modal: Zoom's API secret, Azure's target
// URI and spoken languages, Zoom's spoken language, and the default voice of
// a provider with a text-to-speech model. They sit after the Models card.

const AZURE_PORTAL_URL = "https://portal.azure.com/";

/** The voice settings in a provider form. `voice_config` is built from them
 *  on submit (`toVoiceRequestValues`). */
export interface VoiceFormFields {
  /** Zoom's second credential; the stored one shows as a placeholder. */
  api_secret?: string;
  default_voice: string;
  /** Comma-separated locales (Azure). */
  stt_languages: string;
  /** One locale (Zoom). */
  stt_language: string;
}

export type VoiceFormValues = BaseLLMFormValues & VoiceFormFields;

/** The models of the form that serve text to speech and are selected. */
function hasSelectedTtsModel(models: ModelConfiguration[]): boolean {
  return models.some((model) => model.is_visible && model.supports_tts);
}

/** The voice fields' initial values for a provider. */
export function voiceInitialValues(
  providerName: string,
  existingLlmProvider: LLMProviderView | undefined
): VoiceFormFields {
  const config = existingLlmProvider?.voice_config ?? {};
  const languageOptions =
    getProvider(providerName).voice?.sttLanguageOptions ?? [];
  const storedLanguage =
    typeof config.language === "string" ? config.language : "";
  return {
    ...(providerName === "zoom_ai" && {
      api_secret: existingLlmProvider?.api_secret ?? "",
    }),
    default_voice:
      typeof config.default_voice === "string" ? config.default_voice : "",
    stt_languages: sttLanguagesToInput(config.stt_languages),
    stt_language: languageOptions.includes(storedLanguage)
      ? storedLanguage
      : (languageOptions[0] ?? ""),
  };
}

/**
 * The form values as the provider save takes them: the voice fields folded
 * into `voice_config`, which keeps the stored keys the form does not own
 * (e.g. Azure's `speech_region`).
 */
export function toVoiceRequestValues(
  values: VoiceFormValues,
  providerName: string,
  existingLlmProvider: LLMProviderView | undefined
): BaseLLMFormValues & { api_secret?: string; voice_config: VoiceConfig } {
  const {
    default_voice: defaultVoice,
    stt_languages: sttLanguages,
    stt_language: sttLanguage,
    ...rest
  } = values;
  const entry = getProvider(providerName).voice;
  const config: VoiceConfig = { ...existingLlmProvider?.voice_config };
  if (defaultVoice && hasSelectedTtsModel(values.model_configurations)) {
    config.default_voice = defaultVoice;
  } else {
    delete config.default_voice;
  }
  if (entry?.sttLanguages) {
    const languages = parseSttLanguages(sttLanguages);
    if (languages.length > 0) {
      config.stt_languages = languages;
    } else {
      delete config.stt_languages;
    }
  }
  if (entry?.sttLanguageOptions) {
    config.language = sttLanguage;
  }
  return { ...rest, voice_config: config };
}

/** The Yup rules of the voice fields a provider shows. */
export function voiceValidationShape(
  t: ReturnType<typeof useTranslations<"admin.voice">>,
  providerName: string,
  isEditing: boolean
): Yup.ObjectShape {
  const entry = getProvider(providerName).voice;
  return {
    ...(providerName === "zoom_ai" &&
      !isEditing && {
        api_secret: Yup.string().required(t("setupModal.apiSecret.required")),
      }),
    ...(providerName === "azure_speech" && {
      api_base: Yup.string().required(t("setupModal.targetUri.required")),
    }),
    ...(entry?.sttLanguages && {
      stt_languages: Yup.string().test(
        "locales",
        t("setupModal.sttLanguages.invalid"),
        (value, context) => {
          if (!value) return true;
          const languages = parseSttLanguages(value);
          const bases = languages.map((lang) =>
            (lang.split("-")[0] ?? "").toLowerCase()
          );
          if (
            new Set(bases).size !== bases.length ||
            !languages.every((lang) => STT_LOCALE_PATTERN.test(lang))
          ) {
            return false;
          }
          const parent: unknown = context.parent;
          const targetUri: unknown = getIn(parent, "api_base");
          const cap = maxSttLanguagesForTargetUri(
            typeof targetUri === "string" ? targetUri : ""
          );
          if (languages.length > cap) {
            return context.createError({
              message:
                cap === MAX_STT_LANGUAGES
                  ? t("setupModal.sttLanguages.azureCapExceeded", { cap })
                  : t("setupModal.sttLanguages.selfHostedCapExceeded", {
                      cap,
                    }),
            });
          }
          return true;
        }
      ),
    }),
    ...(entry?.sttLanguageOptions && {
      stt_language: Yup.string()
        .oneOf(entry.sttLanguageOptions, t("setupModal.sttLanguage.invalid"))
        .required(t("setupModal.sttLanguage.required")),
    }),
  };
}

// ─── APISecretField ─────────────────────────────────────────────────────────

export interface APISecretFieldProps {
  entry: VoiceSettingsEntry;
  companyName: string;
}

/** Zoom's API secret, entered with its API key. */
export function APISecretField({ entry, companyName }: APISecretFieldProps) {
  const t = useTranslations("admin.voice.setupModal");
  const { initialValues } = useFormikContext<VoiceFormValues>();
  return (
    <InputPadder>
      <InputVertical
        withLabel="api_secret"
        title={t("apiSecret.label")}
        subDescription={markdown(
          t("apiSecret.description", {
            url: entry.apiKeyUrl,
            provider: companyName,
          })
        )}
      >
        <PasswordInputTypeInField
          name="api_secret"
          aria-label={t("apiSecret.label")}
          placeholder={t("apiSecret.placeholder")}
          existingValue={initialValues.api_secret || undefined}
        />
      </InputVertical>
    </InputPadder>
  );
}

// ─── TargetUriField ─────────────────────────────────────────────────────────

/** Azure Speech's endpoint, stored as the provider's API base. */
export function TargetUriField() {
  const t = useTranslations("admin.voice.setupModal");
  const tPlaceholders = useTranslations("common.placeholders");
  const { appName } = useSettings();
  return (
    <InputPadder>
      <InputVertical
        withLabel="api_base"
        title={t("targetUri.label")}
        subDescription={markdown(
          t("targetUri.description", {
            portalUrl: AZURE_PORTAL_URL,
            appName: escapeMarkdown(appName),
          })
        )}
      >
        <InputTypeInField
          name="api_base"
          placeholder={tPlaceholders("azure.speechEndpoint")}
        />
      </InputVertical>
    </InputPadder>
  );
}

// ─── SpokenLanguagesField ───────────────────────────────────────────────────

export interface SpokenLanguagesFieldProps {
  docsUrl: string;
}

/** The locales users may speak (Azure), comma-separated. */
export function SpokenLanguagesField({ docsUrl }: SpokenLanguagesFieldProps) {
  const t = useTranslations("admin.voice");
  return (
    <InputPadder>
      <InputVertical
        withLabel="stt_languages"
        title={t("setupModal.sttLanguages.label")}
        subDescription={markdown(
          t("setupModal.sttLanguages.description", { docsUrl })
        )}
      >
        <InputTypeInField
          name="stt_languages"
          placeholder={t("placeholders.languages")}
        />
      </InputVertical>
    </InputPadder>
  );
}

// ─── SpokenLanguageField ────────────────────────────────────────────────────

export interface SpokenLanguageFieldProps {
  entry: VoiceSettingsEntry;
}

/** The one locale a provider transcribes (Zoom). */
export function SpokenLanguageField({ entry }: SpokenLanguageFieldProps) {
  const t = useTranslations("admin.voice.setupModal");
  const tInputSelect = useTranslations("common.inputSelect");
  return (
    <InputPadder>
      <InputVertical
        withLabel="stt_language"
        title={t("sttLanguage.label")}
        subDescription={markdown(
          t("sttLanguage.description", { docsUrl: entry.docsUrl })
        )}
      >
        <InputSingleSelectField
          name="stt_language"
          placeholder={tInputSelect("placeholder.fallback")}
          aria-label={t("sttLanguage.label")}
          options={(entry.sttLanguageOptions ?? []).map((language) => ({
            value: language,
            title: language,
          }))}
        />
      </InputVertical>
    </InputPadder>
  );
}

// ─── DefaultVoiceField ──────────────────────────────────────────────────────

interface VoiceOptionResponse {
  id: string;
  name: string;
}

export interface DefaultVoiceFieldProps {
  providerName: string;
  entry: VoiceSettingsEntry;
  companyName: string;
  /** Sets the field off from the fields above it, when it shows. */
  withDivider?: boolean;
}

/**
 * The voice spoken responses use. Shown while a text-to-speech model is
 * selected. A closed set: an admin picks a voice, never types one, and the
 * list filters by search because some providers offer hundreds.
 */
export function DefaultVoiceField({
  providerName,
  entry,
  companyName,
  withDivider,
}: DefaultVoiceFieldProps) {
  const t = useTranslations("admin.voice.setupModal");
  const { values, setFieldValue } = useFormikContext<VoiceFormValues>();
  const showField = hasSelectedTtsModel(values.model_configurations);
  const { data, isLoading } = useSWR<VoiceOptionResponse[]>(
    showField
      ? values.id != null
        ? SWR_KEYS.adminLlmProviderVoices(values.id)
        : SWR_KEYS.adminLlmVoicesByType(providerName)
      : null,
    errorHandlingFetcher,
    { revalidateOnFocus: false }
  );
  const options = useMemo(
    () =>
      (data ?? []).map((voice) => ({
        value: voice.id,
        title: voice.name,
        description: voice.id,
      })),
    [data]
  );

  // A new provider starts on the first voice, as the provider would.
  const firstVoice = options[0]?.value;
  useEffect(() => {
    if (values.id == null && !values.default_voice && firstVoice) {
      void setFieldValue("default_voice", firstVoice);
    }
  }, [values.id, values.default_voice, firstVoice, setFieldValue]);

  if (!showField) return null;
  return (
    <>
      {withDivider && <InputDivider />}
      <InputPadder>
        <InputVertical
          withLabel="default_voice"
          title={t("voice.label")}
          subDescription={markdown(
            t("voice.description", {
              docsLabel: entry.voiceDocsUrl?.label ?? companyName,
              docsUrl: entry.voiceDocsUrl?.url ?? entry.docsUrl,
            })
          )}
        >
          <InputSingleSelectField
            name="default_voice"
            aria-label={t("voice.label")}
            search
            options={options}
            placeholder={
              isLoading ? t("voice.loadingPlaceholder") : t("voice.placeholder")
            }
            disabled={isLoading}
          />
        </InputVertical>
      </InputPadder>
    </>
  );
}
