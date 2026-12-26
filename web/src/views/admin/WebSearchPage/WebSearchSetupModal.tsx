"use client";

import { IconLoader } from "@opal/loaders";
import { Formik, Form } from "formik";
import { useTranslations } from "next-intl";
import * as Yup from "yup";
import { SvgArrowExchange } from "@opal/icons";
import { SvgOnyxLogo } from "@opal/logos";
import { Button } from "@opal/components";
import { Modal } from "@opal/components";
import { useModalClose } from "@opal/components";
import { toast } from "@opal/layouts";
import { useWebSearchProviders } from "@/lib/webSearch/hooks";
import {
  buildSearchProviderConfig,
  buildContentProviderConfig,
  getSingleConfigFieldValueForForm,
  getSingleContentConfigFieldValueForForm,
  getSearchConfigField,
  getContentConfigField,
  searchProviderRequiresApiKey,
  getSearchProviderDisplayLabel,
  SEARCH_PROVIDER_DETAILS,
  CONTENT_PROVIDER_DETAILS,
} from "@/lib/webSearch/utils";
import { connectProviderFlow } from "@/lib/webSearch/svc";
import type {
  WebSearchProviderType,
  WebSearchProviderView,
  WebContentProviderView,
} from "@/lib/webSearch/types";
import {
  ApiKeyField,
  ConfigTextField,
} from "@/views/admin/WebSearchPage/shared";

interface FormValues {
  api_key: string;
  config: string;
}

export type ProviderModalState =
  | {
      category: "search";
      providerType: WebSearchProviderType;
      provider: WebSearchProviderView | null;
    }
  | {
      category: "content";
      providerType: string;
      provider: WebContentProviderView | null;
    };

export interface WebSearchSetupModalProps {
  state: ProviderModalState;
}

export function WebSearchSetupModal({ state }: WebSearchSetupModalProps) {
  const t = useTranslations("admin.webSearch");
  const onClose = useModalClose();
  const { category, providerType, provider } = state;
  const {
    searchProviders,
    contentProviders,
    mutateSearchProviders,
    mutateContentProviders,
  } = useWebSearchProviders();

  const exaSibling =
    providerType === "exa"
      ? category === "search"
        ? {
            category: "content" as const,
            existingProviderId:
              contentProviders.find((p) => p.provider_type === "exa")?.id ??
              null,
            existingProviderName:
              contentProviders.find((p) => p.provider_type === "exa")?.name ??
              null,
          }
        : {
            category: "search" as const,
            existingProviderId:
              searchProviders.find((p) => p.provider_type === "exa")?.id ??
              null,
            existingProviderName:
              searchProviders.find((p) => p.provider_type === "exa")?.name ??
              null,
          }
      : undefined;

  const isEditing = !!provider && provider.id > 0;
  const hasStoredKey = !!(
    provider &&
    provider.id > 0 &&
    provider.masked_api_key
  );

  const requiresApiKey =
    category === "search"
      ? searchProviderRequiresApiKey(providerType)
      : providerType !== "onyx_web_crawler";

  const configField =
    category === "search"
      ? getSearchConfigField(providerType, t)
      : getContentConfigField(providerType, t);

  const providerLabel =
    category === "search"
      ? getSearchProviderDisplayLabel(providerType, provider?.name)
      : (CONTENT_PROVIDER_DETAILS[providerType]?.label ?? providerType);

  const icon =
    category === "search"
      ? SEARCH_PROVIDER_DETAILS[
          providerType as keyof typeof SEARCH_PROVIDER_DETAILS
        ]?.logo
      : CONTENT_PROVIDER_DETAILS[providerType]?.logo;

  const apiKeyUrl =
    category === "search"
      ? SEARCH_PROVIDER_DETAILS[
          providerType as keyof typeof SEARCH_PROVIDER_DETAILS
        ]?.apiKeyUrl
      : undefined;

  const initialApiKey =
    provider && provider.id > 0 ? (provider.masked_api_key ?? "") : "";

  const initialConfig = configField
    ? (category === "search"
        ? getSingleConfigFieldValueForForm(providerType, provider)
        : getSingleContentConfigFieldValueForForm(providerType, provider)) ||
      configField.defaultValue ||
      ""
    : "";

  const initialValues: FormValues = {
    api_key: initialApiKey,
    config: initialConfig,
  };

  const validationSchema = Yup.object().shape({
    api_key:
      requiresApiKey && !hasStoredKey
        ? Yup.string().required(t("setupModal.apiKey.required"))
        : Yup.string(),
    config: configField
      ? Yup.string().required(
          t("setupModal.config.required", { title: configField.title })
        )
      : Yup.string(),
  });

  async function mutate() {
    // Providers whose key the backend syncs to the other side need both lists
    // refreshed so the sibling card leaves the disconnected state.
    const syncsSiblingSide = ["exa", "tavily", "firecrawl"].includes(
      providerType
    );
    if (category === "search") {
      await mutateSearchProviders();
      if (syncsSiblingSide) await mutateContentProviders();
    } else {
      await mutateContentProviders();
      if (syncsSiblingSide) await mutateSearchProviders();
    }
  }

  async function handleSubmit(
    values: FormValues,
    { setSubmitting }: { setSubmitting: (v: boolean) => void }
  ) {
    const apiKeyChanged = requiresApiKey && values.api_key !== initialApiKey;

    const config =
      category === "search"
        ? buildSearchProviderConfig(
            providerType,
            values.config,
            isEditing ? provider.config : undefined
          )
        : buildContentProviderConfig(providerType, values.config);

    const configChanged = values.config !== initialConfig;

    try {
      await connectProviderFlow({
        category,
        providerType,
        existingProviderId: provider && provider.id > 0 ? provider.id : null,
        existingProviderName:
          provider && provider.id > 0 ? provider.name : null,
        existingProviderHasApiKey: hasStoredKey,
        displayName: providerLabel,
        providerRequiresApiKey: requiresApiKey,
        apiKeyChangedForProvider: apiKeyChanged,
        apiKey: values.api_key,
        config,
        configChanged,
        exaSibling,
        onValidating: () => {},
        onSaving: () => {},
        onError: (message) => toast.error(message),
        onClose: () => {
          toast.success(t("setupModal.connectSuccess.message"));
          onClose?.();
        },
        mutate,
      });
    } finally {
      setSubmitting(false);
    }
  }

  const hasNoFields = !requiresApiKey && !configField;

  return (
    <Modal open onOpenChange={onClose}>
      <Modal.Content width="sm" preventAccidentalClose>
        <Formik
          initialValues={initialValues}
          validationSchema={validationSchema}
          onSubmit={handleSubmit}
        >
          {({ isSubmitting, dirty, isValid }) => (
            <Form>
              <Modal.Header
                icon={icon}
                moreIcon1={SvgArrowExchange}
                moreIcon2={SvgOnyxLogo}
                title={
                  isEditing
                    ? t("setupModal.editHeader.title", {
                        provider: providerLabel,
                      })
                    : t("setupModal.createHeader.title", {
                        provider: providerLabel,
                      })
                }
                onClose={onClose}
              />
              {!hasNoFields && (
                <Modal.Body>
                  {requiresApiKey && (
                    <ApiKeyField
                      providerLabel={providerLabel}
                      apiKeyUrl={apiKeyUrl}
                    />
                  )}
                  {configField && (
                    <ConfigTextField
                      title={configField.title}
                      placeholder={configField.placeholder}
                      subDescription={configField.subDescription}
                    />
                  )}
                </Modal.Body>
              )}
              <Modal.Footer>
                <Button prominence="secondary" type="button" onClick={onClose}>
                  {t("setupModal.cancelButton.label")}
                </Button>
                <Button
                  type="submit"
                  disabled={
                    (!hasNoFields && (!dirty || !isValid)) || isSubmitting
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
