"use client";

import { IconLoader } from "@opal/loaders";
import { escapeMarkdown, markdown } from "@opal/utils";
import { useEffect, useState } from "react";
import { useTranslations } from "next-intl";
import { useSWRConfig } from "swr";
import { refreshLlmProviderCaches } from "@/lib/languageModels/cache";
import { SWR_KEYS } from "@/lib/swr-keys";
import { useSettings } from "@/lib/settings/hooks";
import { Formik, Form } from "formik";
import * as Yup from "yup";
import { SvgOnyxLogo } from "@opal/logos";
import { Modal } from "@opal/components";
import { ConfirmationModalLayout } from "@opal/layouts";
import { InputSingleComboBoxField, InputSingleSelectField } from "@opal/form";
import InputTypeInField from "@/refresh-components/form/InputTypeInField";
import PasswordInputTypeInField from "@/refresh-components/form/PasswordInputTypeInField";
import { InputVertical, toast } from "@opal/layouts";
import { Section } from "@opal/layouts";
import { SvgArrowExchange, SvgUnplug } from "@opal/icons";
import { Button, Text } from "@opal/components";
import { useModalClose } from "@opal/components";
import type {
  VoiceProviderView,
  VoiceProviderCustomConfig,
  VoiceFormValues,
  VoiceOption,
} from "@/lib/voice/types";
import {
  testVoiceProvider,
  upsertVoiceProvider,
  fetchVoicesByType,
  deleteVoiceProvider,
} from "@/lib/voice/svc";
import type { ErrorResponseBody } from "@/lib/fetcher";
import {
  getVoiceProviderDetail,
  resolveModelId,
  parseSttLanguages,
  sttLanguagesToInput,
  maxSttLanguagesForTargetUri,
  MAX_STT_LANGUAGES,
  STT_LOCALE_PATTERN,
  type ProviderMode,
} from "@/lib/voice/utils";

export { type ProviderMode } from "@/lib/voice/utils";

const AZURE_PORTAL_URL = "https://portal.azure.com/";

// ---------------------------------------------------------------------------
// VoiceProviderSetupModal
// ---------------------------------------------------------------------------

type VoiceProviderSetupModalProps = {
  existingProvider: VoiceProviderView | null;
  defaultModelId?: string | null;
  onSuccess: () => void;
  onClose?: () => void;
} & (
  | { mode: ProviderMode; providerType: string }
  | { mode: "connection"; providerType: "zoom" }
);

export function VoiceProviderSetupModal({
  providerType,
  existingProvider,
  mode,
  defaultModelId,
  onSuccess,
  onClose: onCloseProp,
}: VoiceProviderSetupModalProps) {
  const t = useTranslations("admin.voice");
  const tDecision = useTranslations("admin.decisionModels");
  const { mutate } = useSWRConfig();
  const tPlaceholders = useTranslations("common.placeholders");
  const tInputSelect = useTranslations("common.inputSelect");
  const { appName } = useSettings();
  const onClose = useModalClose(onCloseProp);
  const detail = getVoiceProviderDetail(providerType);
  const initialSttModel =
    mode === "stt" && defaultModelId
      ? resolveModelId(defaultModelId)
      : existingProvider
        ? existingProvider.stt_model
        : (detail.sttModels?.[0]?.id ?? "whisper-1");
  const initialTtsModel =
    mode === "tts" && defaultModelId
      ? resolveModelId(defaultModelId)
      : existingProvider
        ? existingProvider.tts_model
        : (detail.ttsModels?.[0]?.id ?? null);
  const sttLanguageOptions = detail.sttLanguageOptions ?? [];
  const defaultSttLanguage = sttLanguageOptions[0]?.id ?? "en-US";
  const existingSttLanguage =
    typeof existingProvider?.custom_config?.language === "string"
      ? existingProvider.custom_config.language
      : null;
  const initialSttLanguage =
    sttLanguageOptions.length > 0
      ? (sttLanguageOptions.find((option) => option.id === existingSttLanguage)
          ?.id ?? defaultSttLanguage)
      : (existingSttLanguage ?? defaultSttLanguage);

  const isEditing = !!existingProvider;

  // Non-form state: dynamic voice options
  const [voiceOptions, setVoiceOptions] = useState<VoiceOption[]>([]);
  const [isLoadingVoices, setIsLoadingVoices] = useState(false);
  const [initialDefaultVoice, setInitialDefaultVoice] = useState(
    existingProvider?.default_voice ?? ""
  );

  useEffect(() => {
    if (mode !== "tts") return;

    setIsLoadingVoices(true);
    fetchVoicesByType(providerType)
      .then((res) => res.json())
      .then((data: Array<{ id: string; name: string }>) => {
        const options = data.map((v) => ({
          value: v.id,
          title: v.name,
          description: v.id,
        }));
        setVoiceOptions(options);
        setInitialDefaultVoice((prev) => {
          if (!prev) return options[0]?.value ?? "";
          // Inworld's static list is only a suggestion; workspace voice IDs are valid.
          if (providerType === "inworld") return prev;
          return options.some((o) => o.value === prev)
            ? prev
            : (options[0]?.value ?? "");
        });
      })
      .catch(() => setVoiceOptions([]))
      .finally(() => setIsLoadingVoices(false));
  }, [mode, providerType]);

  const validationSchema = Yup.object().shape({
    api_key: Yup.string().required(t("setupModal.apiKey.required")),
    api_secret: detail.requiresApiSecret
      ? Yup.string().required(t("setupModal.apiSecret.required"))
      : Yup.string(),
    target_uri:
      providerType === "azure"
        ? Yup.string().required(t("setupModal.targetUri.required"))
        : Yup.string(),
    stt_model: Yup.string().nullable(),
    tts_model: Yup.string().nullable(),
    default_voice: Yup.string(),
    stt_languages:
      mode === "stt" && detail.sttLanguages
        ? Yup.string().test(
            "locales",
            t("setupModal.sttLanguages.invalid"),
            (value, context) => {
              if (!value) return true;
              const languages = parseSttLanguages(value);
              const bases = languages.map((lang) =>
                lang.split("-")[0]!.toLowerCase()
              );
              if (
                new Set(bases).size !== bases.length ||
                !languages.every((lang) => STT_LOCALE_PATTERN.test(lang))
              ) {
                return false;
              }
              const cap = maxSttLanguagesForTargetUri(
                context.parent.target_uri ?? ""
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
          )
        : Yup.string(),
    stt_language:
      mode === "stt" && sttLanguageOptions.length > 0
        ? Yup.string()
            .oneOf(
              sttLanguageOptions.map((option) => option.id),
              t("setupModal.sttLanguage.invalid")
            )
            .required(t("setupModal.sttLanguage.required"))
        : Yup.string(),
  });

  const initialValues: VoiceFormValues = {
    api_key: existingProvider?.api_key ?? "",
    api_secret: existingProvider?.api_secret ?? "",
    target_uri: existingProvider?.target_uri ?? "",
    stt_model: initialSttModel,
    tts_model: initialTtsModel,
    default_voice: initialDefaultVoice,
    stt_languages: sttLanguagesToInput(
      existingProvider?.custom_config?.stt_languages
    ),
    stt_language: initialSttLanguage,
  };

  async function handleSubmit(
    values: VoiceFormValues,
    { setSubmitting }: { setSubmitting: (v: boolean) => void }
  ) {
    const apiKeyChanged = values.api_key !== (existingProvider?.api_key ?? "");
    const apiSecretChanged =
      !!detail.requiresApiSecret &&
      values.api_secret !== (existingProvider?.api_secret ?? "");
    const shouldUseStoredKey = !apiKeyChanged && !!existingProvider?.api_key;
    const shouldUseStoredSecret =
      !!detail.requiresApiSecret &&
      !apiSecretChanged &&
      !!existingProvider?.api_secret;

    try {
      // Preserve config keys the form doesn't own (e.g. speech_region).
      const customConfig: VoiceProviderCustomConfig = {
        ...existingProvider?.custom_config,
      };
      if (mode === "stt" && detail.sttLanguages) {
        const languages = parseSttLanguages(values.stt_languages);
        if (languages.length > 0) {
          customConfig.stt_languages = languages;
        } else {
          delete customConfig.stt_languages;
        }
      }
      if (mode === "stt" && detail.sttLanguageOptions) {
        customConfig.language = values.stt_language || "en-US";
      }

      const testResponse = await testVoiceProvider({
        validation_mode: mode === "connection" ? "decision" : "voice",
        id: existingProvider?.id,
        provider_type: providerType,
        api_key: apiKeyChanged ? values.api_key : undefined,
        api_secret: apiSecretChanged ? values.api_secret : undefined,
        target_uri: values.target_uri || undefined,
        use_stored_key: shouldUseStoredKey,
        use_stored_secret: detail.requiresApiSecret
          ? shouldUseStoredSecret
          : undefined,
        custom_config: customConfig,
      });

      if (!testResponse.ok) {
        const data = await testResponse.json().catch(() => ({}));
        toast.error(
          typeof data?.detail === "string"
            ? data.detail
            : t("setupModal.connectionTestFailed.message")
        );
        setSubmitting(false);
        return;
      }

      const response = await upsertVoiceProvider({
        validation_mode: mode === "connection" ? "decision" : "voice",
        id: existingProvider?.id,
        name: existingProvider?.name ?? detail.label,
        provider_type: providerType,
        api_key: apiKeyChanged ? values.api_key : undefined,
        api_secret: apiSecretChanged ? values.api_secret : undefined,
        api_key_changed: apiKeyChanged,
        api_secret_changed: detail.requiresApiSecret
          ? apiSecretChanged
          : undefined,
        target_uri: values.target_uri || undefined,
        custom_config: customConfig,
        stt_model: values.stt_model,
        tts_model: values.tts_model,
        default_voice: values.default_voice,
        activate_stt:
          mode === "connection"
            ? false
            : isEditing
              ? (existingProvider?.is_default_stt ?? false)
              : mode === "stt",
        activate_tts:
          mode === "connection"
            ? false
            : isEditing
              ? (existingProvider?.is_default_tts ?? false)
              : mode === "tts",
      });

      if (response.ok) {
        await Promise.all([
          mutate(SWR_KEYS.voiceProviders),
          refreshLlmProviderCaches(mutate),
        ]);
        onSuccess();
      } else {
        const data: ErrorResponseBody = await response.json().catch(() => ({}));
        toast.error(
          typeof data?.detail === "string"
            ? data.detail
            : t("setupModal.saveError.message")
        );
      }
    } catch {
      toast.error(t("setupModal.saveError.message"));
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <Modal open onOpenChange={onClose}>
      <Modal.Content width="sm">
        <Formik
          initialValues={initialValues}
          validationSchema={validationSchema}
          enableReinitialize
          onSubmit={handleSubmit}
        >
          {({ isSubmitting, dirty, isValid }) => (
            <Form>
              <Modal.Header
                icon={detail.icon}
                moreIcon1={SvgArrowExchange}
                moreIcon2={SvgOnyxLogo}
                title={
                  providerType === "zoom"
                    ? tDecision("zoom.title")
                    : isEditing
                      ? t("setupModal.editHeader.title", {
                          provider: detail.label,
                        })
                      : t("setupModal.createHeader.title", {
                          provider: detail.label,
                        })
                }
                description={
                  providerType === "zoom"
                    ? tDecision("zoom.description")
                    : t("setupModal.header.description", {
                        provider: detail.label,
                      })
                }
                onClose={onClose}
              />
              <Modal.Body>
                <Section gap={4} alignItems="stretch">
                  {providerType === "azure" && (
                    <InputVertical
                      title={t("setupModal.targetUri.label")}
                      subDescription={markdown(
                        t("setupModal.targetUri.description", {
                          portalUrl: AZURE_PORTAL_URL,
                          appName: escapeMarkdown(appName),
                        })
                      )}
                      withLabel="target_uri"
                    >
                      <InputTypeInField
                        name="target_uri"
                        placeholder={tPlaceholders("azure.speechEndpoint")}
                      />
                    </InputVertical>
                  )}

                  <InputVertical
                    title={t("setupModal.apiKey.label")}
                    subDescription={markdown(
                      t("setupModal.apiKey.description", {
                        url: detail.apiKeyUrl ?? "",
                        provider: detail.label,
                      })
                    )}
                    withLabel="api_key"
                  >
                    <PasswordInputTypeInField
                      name="api_key"
                      aria-label={t("setupModal.apiKey.label")}
                      placeholder={t("setupModal.apiKey.placeholder")}
                      existingValue={existingProvider?.api_key ?? undefined}
                    />
                  </InputVertical>

                  {detail.requiresApiSecret && (
                    <InputVertical
                      title={t("setupModal.apiSecret.label")}
                      subDescription={markdown(
                        t("setupModal.apiSecret.description", {
                          url: detail.apiKeyUrl ?? "",
                          provider: detail.label,
                        })
                      )}
                      withLabel="api_secret"
                    >
                      <PasswordInputTypeInField
                        name="api_secret"
                        aria-label={t("setupModal.apiSecret.label")}
                        placeholder={t("setupModal.apiSecret.placeholder")}
                        existingValue={
                          existingProvider?.api_secret ?? undefined
                        }
                      />
                    </InputVertical>
                  )}

                  {mode === "stt" && detail.sttLanguages && (
                    <InputVertical
                      title={t("setupModal.sttLanguages.label")}
                      subDescription={markdown(
                        t("setupModal.sttLanguages.description", {
                          docsUrl: detail.sttLanguages.docsUrl,
                        })
                      )}
                      withLabel="stt_languages"
                    >
                      <InputTypeInField
                        name="stt_languages"
                        placeholder={t("placeholders.languages")}
                      />
                    </InputVertical>
                  )}

                  {mode === "stt" && detail.sttLanguageOptions && (
                    <InputVertical
                      title={t("setupModal.sttLanguage.label")}
                      subDescription={markdown(
                        t("setupModal.sttLanguage.description", {
                          docsUrl: detail.docsUrl ?? "",
                        })
                      )}
                      withLabel="stt_language"
                    >
                      <InputSingleSelectField
                        name="stt_language"
                        placeholder={tInputSelect("placeholder.fallback")}
                        aria-label={t("setupModal.sttLanguage.label")}
                        options={detail.sttLanguageOptions.map((language) => ({
                          value: language.id,
                          title: language.name,
                        }))}
                      />
                    </InputVertical>
                  )}

                  {mode === "stt" && (detail.sttModels?.length ?? 0) > 1 && (
                    <InputVertical
                      title={t("setupModal.sttModel.label")}
                      withLabel="stt_model"
                    >
                      <InputSingleSelectField
                        name="stt_model"
                        placeholder={tInputSelect("placeholder.fallback")}
                        options={detail.sttModels!.map((m) => ({
                          value: m.id,
                          title: m.name,
                        }))}
                      />
                    </InputVertical>
                  )}

                  {mode === "tts" && (
                    <>
                      {(detail.ttsModels?.length ?? 0) > 1 && (
                        <InputVertical
                          title={t("setupModal.ttsModel.label")}
                          subDescription={t("setupModal.ttsModel.description", {
                            appName,
                          })}
                          withLabel="tts_model"
                        >
                          <InputSingleSelectField
                            name="tts_model"
                            placeholder={tInputSelect("placeholder.fallback")}
                            options={detail.ttsModels!.map((m) => ({
                              value: m.id,
                              title: m.name,
                            }))}
                          />
                        </InputVertical>
                      )}

                      <InputVertical
                        title={t("setupModal.voice.label")}
                        subDescription={markdown(
                          t("setupModal.voice.description", {
                            docsLabel:
                              detail.voiceDocsUrl?.label ?? detail.label,
                            docsUrl:
                              detail.voiceDocsUrl?.url ?? detail.docsUrl ?? "",
                          })
                        )}
                        withLabel="default_voice"
                      >
                        <InputSingleComboBoxField
                          name="default_voice"
                          options={voiceOptions}
                          placeholder={
                            isLoadingVoices
                              ? t("setupModal.voice.loadingPlaceholder")
                              : t("setupModal.voice.placeholder")
                          }
                          disabled={isLoadingVoices}
                          mode="open"
                        />
                      </InputVertical>
                    </>
                  )}
                </Section>
              </Modal.Body>
              <Modal.Footer>
                <Button prominence="secondary" onClick={onClose}>
                  {t("setupModal.cancelButton.label")}
                </Button>
                <Button
                  type="submit"
                  disabled={
                    isSubmitting ||
                    !isValid ||
                    (!dirty && mode !== "connection")
                  }
                  icon={isSubmitting ? IconLoader : undefined}
                >
                  {isEditing
                    ? t("setupModal.updateButton.label")
                    : t("setupModal.connectButton.label")}
                </Button>
              </Modal.Footer>
            </Form>
          )}
        </Formik>
      </Modal.Content>
    </Modal>
  );
}

// ---------------------------------------------------------------------------
// VoiceDisconnectModal
// ---------------------------------------------------------------------------

interface VoiceDisconnectModalProps {
  disconnectTarget: {
    providerId: number;
    providerLabel: string;
    providerType: string;
  };
  hasAlternatives: boolean;
  onSuccess: () => void;
}

export function VoiceDisconnectModal({
  disconnectTarget,
  hasAlternatives,
  onSuccess,
}: VoiceDisconnectModalProps) {
  const t = useTranslations("admin.voice");
  const tDecision = useTranslations("admin.decisionModels");
  const { mutate } = useSWRConfig();
  const onClose = useModalClose();
  const [isSubmitting, setIsSubmitting] = useState(false);

  async function handleDisconnect() {
    setIsSubmitting(true);
    try {
      const res = await deleteVoiceProvider(disconnectTarget.providerId);
      if (!res.ok) {
        const body: ErrorResponseBody = await res.json().catch(() => ({}));
        throw new Error(
          typeof body?.detail === "string"
            ? body.detail
            : t("disconnectModal.disconnectError.message")
        );
      }
      toast.success(
        t("disconnectModal.disconnectSuccess.message", {
          label: disconnectTarget.providerLabel,
        })
      );
      await Promise.all([
        mutate(SWR_KEYS.voiceProviders),
        refreshLlmProviderCaches(mutate),
      ]);
      onSuccess();
      onClose?.();
    } catch (err) {
      toast.error(
        err instanceof Error ? err.message : t("unexpectedError.message")
      );
    } finally {
      setIsSubmitting(false);
    }
  }

  return (
    <ConfirmationModalLayout
      icon={SvgUnplug}
      title={t("disconnectModal.header.title", {
        label: disconnectTarget.providerLabel,
      })}
      description={
        disconnectTarget.providerType === "zoom"
          ? tDecision("zoom.removeDescription")
          : t("disconnectModal.header.description")
      }
      submit={
        <Button
          variant="danger"
          onClick={() => void handleDisconnect()}
          disabled={isSubmitting}
        >
          {t("disconnectModal.submitButton.label")}
        </Button>
      }
    >
      <Section alignItems="start" gap={2}>
        <Text color="text-03">
          {markdown(
            t("disconnectModal.body.description", {
              label: disconnectTarget.providerLabel,
            })
          )}
        </Text>
        {!hasAlternatives && (
          <Text color="text-03">
            {t("disconnectModal.connectAnother.description")}
          </Text>
        )}
      </Section>
    </ConfirmationModalLayout>
  );
}
