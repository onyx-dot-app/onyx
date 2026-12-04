"use client";

import { useState } from "react";
import { useTimeout } from "@opal/hooks";
import useSWR from "swr";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import { useTranslations } from "next-intl";
import { Form, Formik, FormikProps } from "formik";
import ProviderModal from "@/sections/modals/ProviderModal";
import { ModelIcon } from "@/lib/languageModels/components";
import ConnectionProviderIcon from "@/refresh-components/ConnectionProviderIcon";
import {
  testImageGenerationApiKey,
  updateImageGenerationConfig,
  type ImageGenerationCredentials,
} from "@/views/admin/ImageGenerationPage/svc";
import { APIFormFieldState } from "@/refresh-components/form/types";
import {
  ImageGenFormWrapperProps,
  ImageGenFormChildProps,
  ImageGenSubmitPayload,
  FormValues,
} from "@/views/admin/ImageGenerationPage/forms/types";
import { toast } from "@opal/layouts";

export function ImageGenFormWrapper<T extends FormValues>({
  modal,
  imageProvider,
  existingConfig,
  onSuccess,
  title,
  description,
  initialValues,
  validationSchema,
  children,
  transformValues,
  getInitialValuesFromCredentials,
}: ImageGenFormWrapperProps<T>) {
  const t = useTranslations("admin.imageGeneration");
  // State management
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [apiStatus, setApiStatus] = useState<APIFormFieldState>("idle");
  const [showApiMessage, setShowApiMessage] = useState(false);
  const [errorMessage, setErrorMessage] = useState("");

  const isEditMode = !!existingConfig;

  // Edit mode loads the saved credentials into the form while the modal is open.
  const { data: credentials, isLoading: isLoadingCredentials } =
    useSWR<ImageGenerationCredentials>(
      existingConfig && modal.isOpen
        ? SWR_KEYS.imageGenCredentials(existingConfig.image_provider_id)
        : null,
      errorHandlingFetcher,
      { revalidateOnFocus: false, revalidateOnReconnect: false }
    );
  const mergedInitialValues: T =
    credentials && getInitialValuesFromCredentials
      ? {
          ...initialValues,
          ...getInitialValuesFromCredentials(credentials, imageProvider),
        }
      : initialValues;

  // A closed modal drops its connection message.
  const [wasOpen, setWasOpen] = useState(modal.isOpen);
  if (wasOpen !== modal.isOpen) {
    setWasOpen(modal.isOpen);
    if (!modal.isOpen) {
      setApiStatus("idle");
      setShowApiMessage(false);
      setErrorMessage("");
    }
  }

  // Close modal after successful connection (1 second delay)
  useTimeout(
    () => {
      onSuccess();
      modal.toggle(false);
    },
    apiStatus === "success" && !isSubmitting ? 1000 : null
  );

  const resetApiState = () => {
    if (showApiMessage) {
      setShowApiMessage(false);
      setApiStatus("idle");
      setErrorMessage("");
    }
  };

  const handleSubmit = async (values: T) => {
    setIsSubmitting(true);
    setShowApiMessage(true);
    setApiStatus("loading");

    try {
      // Get the submit payload from transformValues or use defaults
      const payload: ImageGenSubmitPayload = transformValues
        ? transformValues(values)
        : {
            modelName: imageProvider.model_name,
            provider: imageProvider.provider_name,
            apiKey: (values as Record<string, unknown>).api_key as
              | string
              | undefined,
          };

      const apiKeyValue = (values as Record<string, unknown>).api_key as string;
      // Check if the API key was changed from its masked value
      // A masked key contains "****", so if present, user hasn't entered a new key
      const apiKeyChanged = !apiKeyValue?.includes("****");

      // Test the API key first (only if changed)
      if (apiKeyChanged) {
        const result = await testImageGenerationApiKey(payload.modelName, {
          provider: payload.provider,
          apiKey: payload.apiKey,
          apiBase: payload.apiBase,
          apiVersion: payload.apiVersion,
          deploymentName: payload.deploymentName,
          customConfig: payload.customConfig,
        });

        if (!result.ok) {
          setApiStatus("error");
          setErrorMessage(
            result.errorMessage || t("form.apiKeyValidationFailed.message")
          );
          setIsSubmitting(false);
          return;
        }
      }

      if (existingConfig) {
        await updateImageGenerationConfig(existingConfig.image_provider_id, {
          modelName: payload.modelName,
          provider: payload.provider,
          apiKey: payload.apiKey,
          apiBase: payload.apiBase,
          apiVersion: payload.apiVersion,
          deploymentName: payload.deploymentName,
          customConfig: payload.customConfig,
          apiKeyChanged,
        });
      }

      setApiStatus("success");
      setErrorMessage("");
      setIsSubmitting(false);
    } catch (error) {
      const message =
        error instanceof Error ? error.message : t("form.unknownError.message");
      setApiStatus("error");
      setErrorMessage(message);
      toast.error(message);
      setIsSubmitting(false);
    }
  };

  const icon = () => (
    <ConnectionProviderIcon
      icon={<ModelIcon provider={imageProvider.provider_name} size={24} />}
    />
  );

  // Create child props
  const createChildProps = (
    formikProps: FormikProps<T>
  ): ImageGenFormChildProps<T> => ({
    formikProps,
    apiStatus,
    setApiStatus,
    showApiMessage,
    setShowApiMessage,
    errorMessage,
    setErrorMessage,
    isSubmitting,
    disabled: isSubmitting || isLoadingCredentials,
    isEditMode,
    isLoadingCredentials,
    resetApiState,
    imageProvider,
  });

  return (
    <Formik<T>
      initialValues={mergedInitialValues}
      onSubmit={handleSubmit}
      validationSchema={validationSchema}
      enableReinitialize
    >
      {(formikProps) => {
        const childProps = createChildProps(formikProps);

        return (
          <ProviderModal
            open={modal.isOpen}
            onOpenChange={modal.toggle}
            title={title}
            description={description}
            icon={icon}
            onSubmit={formikProps.submitForm}
            submitDisabled={!formikProps.isValid || isSubmitting}
            isSubmitting={isSubmitting}
          >
            <Form className="flex flex-col gap-0 bg-background-tint-01 w-full">
              <div className="flex flex-col gap-4 w-full">
                {children(childProps)}
              </div>
            </Form>
          </ProviderModal>
        );
      }}
    </Formik>
  );
}
