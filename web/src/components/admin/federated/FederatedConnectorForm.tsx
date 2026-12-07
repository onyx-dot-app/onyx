"use client";

import { useNavigation } from "@opal/navigation";
import { IconLoader } from "@opal/loaders";
import { getSourceMetadata } from "@/lib/connectors/utils";
import { useState, useEffect } from "react";
import { useTranslations } from "next-intl";
import {
  Button,
  Divider,
  Dropdown,
  InputCheckbox,
  Text,
  Tooltip,
} from "@opal/components";
import {
  ConfigurationFieldSpec,
  FederatedConnectorCreateRequest,
  FederatedConnectorDetail,
} from "@/lib/types";
import {
  CredentialFieldSpec,
  CredentialSchemaResponse,
} from "@/lib/credentials/types";
import type { ConfigurableSources } from "@/lib/connectors/types/source";
import { SourceIcon } from "@/components/SourceIcon";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { richNodes } from "@opal/utils";
import { AlertTriangle, Check, Loader2, Info } from "lucide-react";
import BackButton from "@/refresh-components/buttons/BackButton";
import Title from "@/components/ui/title";
import { toast } from "@opal/layouts";

import { Badge } from "@/components/ui/badge";
import { InputList } from "@opal/components";
import { SvgSettings, SvgTrash } from "@opal/icons";
import { useConnectorReturn } from "@/lib/connectors/returnTo";

export interface FederatedConnectorFormProps {
  connector: ConfigurableSources;
  connectorId?: number; // Optional ID for editing existing connector
  preloadedConnectorData?: FederatedConnectorDetail;
  preloadedCredentialSchema?: CredentialSchemaResponse;
}

interface CredentialForm {
  [key: string]: string;
}

interface ConfigForm {
  [key: string]: string | boolean | string[] | number | undefined;
}

interface FormState {
  credentials: CredentialForm;
  config: ConfigForm;
  schema: Record<string, CredentialFieldSpec> | null;
  configurationSchema: Record<string, ConfigurationFieldSpec> | null;
  schemaError: string | null;
  configurationSchemaError: string | null;
  connectorError: string | null;
}

type FederatedFormTranslate = ReturnType<
  typeof useTranslations<"admin.federated.form">
>;

async function validateCredentials(
  source: string,
  credentials: CredentialForm,
  t: FederatedFormTranslate
): Promise<{ success: boolean; message: string }> {
  try {
    const response = await fetch(
      `/api/federated/sources/federated_${source}/credentials/validate`,
      {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify(credentials),
      }
    );

    if (!response.ok) {
      const errorData = await response.json().catch(() => ({}));
      return {
        success: false,
        message:
          errorData.detail ||
          t("validation.failedStatus", { statusText: response.statusText }),
      };
    }

    const result = await response.json();
    return {
      success: result,
      message: result ? t("validation.valid") : t("validation.invalid"),
    };
  } catch (error) {
    return {
      success: false,
      message: t("validation.error", { error: String(error) }),
    };
  }
}

async function createFederatedConnector(
  source: string,
  credentials: CredentialForm,
  t: FederatedFormTranslate,
  config?: ConfigForm
): Promise<{ success: boolean; message: string }> {
  try {
    const response = await fetch("/api/federated", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        source: `federated_${source}`,
        credentials,
        config: config || {},
      } as FederatedConnectorCreateRequest),
    });

    if (response.ok) {
      return {
        success: true,
        message: t("create.success"),
      };
    } else {
      const errorData = await response.json();
      return {
        success: false,
        message: errorData.detail || t("create.failed"),
      };
    }
  } catch (error) {
    return {
      success: false,
      message: t("genericError.text", { error: String(error) }),
    };
  }
}

async function updateFederatedConnector(
  id: number,
  credentials: CredentialForm | null,
  t: FederatedFormTranslate,
  config?: ConfigForm
): Promise<{ success: boolean; message: string }> {
  try {
    const response = await fetch(`/api/federated/${id}`, {
      method: "PUT",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        credentials: credentials ?? undefined,
        config: config || {},
      }),
    });

    if (response.ok) {
      return {
        success: true,
        message: t("update.success"),
      };
    } else {
      const errorData = await response.json();
      return {
        success: false,
        message: errorData.detail || t("update.failed"),
      };
    }
  } catch (error) {
    return {
      success: false,
      message: t("genericError.text", { error: String(error) }),
    };
  }
}

async function deleteFederatedConnector(
  id: number,
  t: FederatedFormTranslate
): Promise<{ success: boolean; message: string }> {
  try {
    const response = await fetch(`/api/federated/${id}`, {
      method: "DELETE",
    });

    if (response.ok) {
      return {
        success: true,
        message: t("delete.success"),
      };
    } else {
      const errorData = await response.json();
      return {
        success: false,
        message: errorData.detail || t("delete.failed"),
      };
    }
  } catch (error) {
    return {
      success: false,
      message: t("genericError.text", { error: String(error) }),
    };
  }
}

export function FederatedConnectorForm({
  connector,
  connectorId,
  preloadedConnectorData,
  preloadedCredentialSchema,
}: FederatedConnectorFormProps) {
  const t = useTranslations("admin.federated.form");
  const navigation = useNavigation();
  const returnTo = useConnectorReturn();
  const sourceMetadata = getSourceMetadata(connector);
  const isEditMode = connectorId !== undefined;

  const [formState, setFormState] = useState<FormState>({
    // In edit mode, don't populate credentials with masked values from the API.
    // Masked values (e.g. "••••••••••••") would be saved back and corrupt the real credentials.
    credentials: isEditMode ? {} : preloadedConnectorData?.credentials || {},
    config: preloadedConnectorData?.config || {},
    schema: preloadedCredentialSchema?.credentials || null,
    configurationSchema: null,
    schemaError: null,
    configurationSchemaError: null,
    connectorError: null,
  });
  const [credentialsModified, setCredentialsModified] = useState(false);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [submitMessage, setSubmitMessage] = useState<string | null>(null);
  const [submitSuccess, setSubmitSuccess] = useState<boolean | null>(null);
  const [isValidating, setIsValidating] = useState(false);
  const [isDeleting, setIsDeleting] = useState(false);
  const [isLoadingSchema, setIsLoadingSchema] = useState(
    !preloadedCredentialSchema
  );
  const [configValidationErrors, setConfigValidationErrors] = useState<
    Record<string, string>
  >({});

  // Fetch credential schema if not preloaded
  useEffect(() => {
    const fetchCredentialSchema = async () => {
      if (!preloadedCredentialSchema) {
        setIsLoadingSchema(true);
        try {
          const response = await fetch(
            `/api/federated/sources/federated_${connector}/credentials/schema`
          );

          if (!response.ok) {
            throw new Error(
              `Failed to fetch credential schema: ${response.statusText}`
            );
          }

          const responseData = await response.json();
          setFormState((prev) => ({
            ...prev,
            schema: responseData.credentials,
            schemaError: null,
          }));
        } catch (error) {
          console.error("Error fetching credential schema:", error);
          setFormState((prev) => ({
            ...prev,
            schemaError: t("schemaLoadError.message", { error: String(error) }),
          }));
        } finally {
          setIsLoadingSchema(false);
        }
      }
    };

    fetchCredentialSchema();
  }, [connector, preloadedCredentialSchema]);

  // Fetch configuration schema for connector configuration
  useEffect(() => {
    const fetchConfigurationSchema = async () => {
      try {
        const response = await fetch(
          `/api/federated/sources/federated_${connector}/configuration/schema`
        );

        if (!response.ok) {
          throw new Error(
            `Failed to fetch configuration schema: ${response.statusText}`
          );
        }

        const responseData = await response.json();
        const configurationSchema = responseData.configuration;

        // Initialize config with defaults - merge with existing config
        // This ensures boolean fields like search_all_channels have explicit values for UI state
        if (configurationSchema) {
          const configWithDefaults: Record<string, any> = {};
          (Object.entries(configurationSchema) as [string, any][]).forEach(
            ([key, field]) => {
              if (field.default !== undefined) {
                configWithDefaults[key] = field.default;
              }
            }
          );

          setFormState((prev) => ({
            ...prev,
            // Merge defaults first, then overlay saved config values
            config: { ...configWithDefaults, ...prev.config },
            configurationSchema,
            configurationSchemaError: null,
          }));
        } else {
          setFormState((prev) => ({
            ...prev,
            configurationSchema,
            configurationSchemaError: null,
          }));
        }
      } catch (error) {
        console.error("Error fetching configuration schema:", error);
        setFormState((prev) => ({
          ...prev,
          configurationSchemaError: t("configSchemaLoadError.message", {
            error: String(error),
          }),
        }));
      }
    };

    fetchConfigurationSchema();
  }, [connector, isEditMode]);

  // Show loading state at the top level if schema is loading
  if (isLoadingSchema) {
    return (
      <div className="mx-auto w-[800px]">
        <div className="flex flex-col items-center justify-center py-16">
          <Loader2 className="h-8 w-8 animate-spin text-blue-500 mb-4" />
          <div className="text-center">
            <p className="text-lg font-medium text-gray-700 mb-2">
              {t("loadingSchema.title")}
            </p>
            <p className="text-sm text-gray-500">
              {t("loadingSchema.description")}
            </p>
          </div>
        </div>
      </div>
    );
  }

  const handleCredentialChange = (key: string, value: string) => {
    setCredentialsModified(true);
    setFormState((prev) => ({
      ...prev,
      credentials: {
        ...prev.credentials,
        [key]: value,
      },
    }));
  };

  const handleConfigChange = (key: string, value: any) => {
    setFormState((prev) => ({
      ...prev,
      config: {
        ...prev.config,
        [key]: value,
      },
    }));
  };

  const handleValidateCredentials = async () => {
    if (!formState.schema) return;
    if (isEditMode && !credentialsModified) {
      setSubmitMessage(t("validateBeforeEdit.message"));
      setSubmitSuccess(false);
      return;
    }

    setIsValidating(true);
    setSubmitMessage(null);
    setSubmitSuccess(null);

    try {
      const result = await validateCredentials(
        connector,
        formState.credentials,
        t
      );
      setSubmitMessage(result.message);
      setSubmitSuccess(result.success);
    } catch (error) {
      setSubmitMessage(t("validation.error", { error: String(error) }));
      setSubmitSuccess(false);
    } finally {
      setIsValidating(false);
    }
  };

  const handleDeleteConnector = async () => {
    if (!connectorId) return;

    const confirmed = window.confirm(t("deleteConfirm.message"));

    if (!confirmed) return;

    setIsDeleting(true);

    try {
      const result = await deleteFederatedConnector(connectorId, t);

      if (result.success) {
        toast.success(result.message);
        // Redirect after a short delay
        setTimeout(() => {
          navigation.go("/admin/indexing-status");
        }, 500);
      } else {
        toast.error(result.message);
      }
    } catch (error) {
      toast.error(t("deleteError.toast", { error: String(error) }));
    } finally {
      setIsDeleting(false);
    }
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setIsSubmitting(true);
    setSubmitMessage(null);
    setSubmitSuccess(null);

    try {
      const shouldValidateCredentials = !isEditMode || credentialsModified;

      // Validate required fields (skip for credentials in edit mode when unchanged)
      if (formState.schema && shouldValidateCredentials) {
        const missingRequired = Object.entries(formState.schema)
          .filter(
            ([key, field]) => field.required && !formState.credentials[key]
          )
          .map(([key]) => key);

        if (missingRequired.length > 0) {
          setSubmitMessage(
            t("missingFields.message", { fields: missingRequired.join(", ") })
          );
          setSubmitSuccess(false);
          setIsSubmitting(false);
          return;
        }
      }

      // Validate configuration fields (Slack-specific validation)
      const configErrors = getConfigValidationErrors();
      if (Object.keys(configErrors).length > 0) {
        setConfigValidationErrors(configErrors);
        // Show the first error message
        const firstError = Object.values(configErrors)[0] as string;
        setSubmitMessage(firstError);
        setSubmitSuccess(false);
        setIsSubmitting(false);
        return;
      }
      setConfigValidationErrors({});

      // Validate credentials before creating/updating (skip in edit mode when unchanged)
      if (shouldValidateCredentials) {
        const validation = await validateCredentials(
          connector,
          formState.credentials,
          t
        );
        if (!validation.success) {
          setSubmitMessage(
            t("credentialValidationFailed.message", {
              message: validation.message,
            })
          );
          setSubmitSuccess(false);
          setIsSubmitting(false);
          return;
        }
      }

      // Create or update the connector
      const result =
        isEditMode && connectorId
          ? await updateFederatedConnector(
              connectorId,
              credentialsModified ? formState.credentials : null,
              t,
              formState.config
            )
          : await createFederatedConnector(
              connector,
              formState.credentials,
              t,
              formState.config
            );

      setSubmitMessage(result.message);
      setSubmitSuccess(result.success);
      setIsSubmitting(false);

      if (result.success) {
        // Redirect after a short delay, to a page to go back to when one was
        // given (such as the playground's onboarding).
        setTimeout(() => {
          navigation.go(returnTo ?? "/admin/indexing-status");
        }, 500);
      }
    } catch (error) {
      setSubmitMessage(t("genericError.text", { error: String(error) }));
      setSubmitSuccess(false);
      setIsSubmitting(false);
    }
  };

  const renderCredentialFields = () => {
    if (formState.schemaError) {
      return (
        <div className="flex items-center gap-2 p-3 rounded-md bg-red-50 text-red-700 border border-red-200">
          <AlertTriangle size={16} />
          <span className="text-sm">{formState.schemaError}</span>
        </div>
      );
    }

    if (formState.connectorError) {
      return (
        <div className="flex items-center gap-2 p-3 rounded-md bg-red-50 text-red-700 border border-red-200">
          <AlertTriangle size={16} />
          <span className="text-sm">{formState.connectorError}</span>
        </div>
      );
    }

    if (!formState.schema) {
      return (
        <div className="text-sm text-gray-500">
          {t("noCredentialSchema.message")}
        </div>
      );
    }

    return (
      <>
        {Object.entries(formState.schema).map(([fieldKey, fieldSpec]) => (
          <div
            key={fieldKey}
            className="flex items-center justify-between gap-4 py-2"
          >
            <div className="flex-1">
              <div className="mb-1">
                <Text as="p" font="main-ui-action" color="text-04">
                  {richNodes(
                    <>
                      {fieldKey
                        .replace(/_/g, " ")
                        .replace(/\b\w/g, (l) => l.toUpperCase())}
                      {fieldSpec.required && (
                        <span className="text-red-500 ms-1">*</span>
                      )}
                    </>
                  )}
                </Text>
              </div>
              {fieldSpec.description && (
                <Text as="p" font="main-ui-muted" color="text-03">
                  {fieldSpec.description}
                </Text>
              )}
            </div>
            <Input
              id={fieldKey}
              type={fieldSpec.secret ? "password" : "text"}
              placeholder={
                isEditMode && !credentialsModified
                  ? t("credentialField.keepCurrentPlaceholder")
                  : fieldSpec.example
                    ? String(fieldSpec.example)
                    : fieldSpec.description
              }
              value={formState.credentials[fieldKey] || ""}
              onChange={(e) => handleCredentialChange(fieldKey, e.target.value)}
              className="w-96"
              required={!isEditMode && fieldSpec.required}
            />
          </div>
        ))}
      </>
    );
  };

  // Helper to determine if channels input should be disabled for Slack
  const disableSlackChannelInput = (fieldKey: string): boolean => {
    if (connector !== "slack" || fieldKey !== "channels") {
      return false;
    }
    // Disable channels field when search_all_channels is true
    return formState.config.search_all_channels === true;
  };

  // Helper to determine if channels field is required for Slack
  const isSlackChannelsRequired = (): boolean => {
    if (connector !== "slack") {
      return false;
    }
    // Channels are required when search_all_channels is false
    return formState.config.search_all_channels === false;
  };

  // Get validation errors for configuration fields (Slack-specific)
  const getConfigValidationErrors = (): Record<string, string> => {
    const errors: Record<string, string> = {};

    if (connector === "slack") {
      // Check if channels are required but not provided
      if (
        formState.config.search_all_channels === false &&
        (!formState.config.channels ||
          !Array.isArray(formState.config.channels) ||
          formState.config.channels.length === 0)
      ) {
        errors.channels = t("channelsRequired.error");
      }
    }

    return errors;
  };

  const renderConfigFields = () => {
    if (formState.configurationSchemaError) {
      return (
        <div className="flex items-center gap-2 p-3 rounded-md bg-red-50 text-red-700 border border-red-200">
          <AlertTriangle size={16} />
          <span className="text-sm">{formState.configurationSchemaError}</span>
        </div>
      );
    }

    if (!formState.configurationSchema) {
      return (
        <div className="text-sm text-gray-500">
          {t("noConfigSchema.message")}
        </div>
      );
    }

    const channelInputPlaceholder = t("channelInput.placeholder");

    return (
      <>
        {Object.entries(formState.configurationSchema).map(
          ([fieldKey, fieldSpec]) => {
            const isBoolType = fieldSpec.type === "bool";
            const isListType = fieldSpec.type.startsWith("list[");

            return (
              <div key={fieldKey} className="space-y-2 w-full">
                {isBoolType ? (
                  <div className="flex items-center gap-3 py-2">
                    <InputCheckbox
                      checked={
                        formState.config[fieldKey] !== undefined
                          ? Boolean(formState.config[fieldKey])
                          : Boolean(fieldSpec.default)
                      }
                      onCheckedChange={(checked) =>
                        handleConfigChange(fieldKey, checked)
                      }
                    />
                    <div className="flex-1">
                      <Text as="p" font="main-ui-action" color="text-04">
                        {fieldKey
                          .replace(/_/g, " ")
                          .replace(/\b\w/g, (l) => l.toUpperCase())}
                      </Text>
                      {fieldSpec.description && (
                        <Text as="p" font="main-ui-muted" color="text-03">
                          {fieldSpec.description}
                        </Text>
                      )}
                    </div>
                  </div>
                ) : (
                  <>
                    {isListType ? (
                      <>
                        <Text as="p" font="main-ui-action" color="text-04">
                          {richNodes(
                            <>
                              {fieldSpec.description ||
                                fieldKey
                                  .replace(/_/g, " ")
                                  .replace(/\b\w/g, (l) => l.toUpperCase())}
                              {(fieldSpec.required ||
                                (fieldKey === "channels" &&
                                  isSlackChannelsRequired())) && (
                                <span className="text-red-500 ms-1">*</span>
                              )}
                            </>
                          )}
                        </Text>
                        <InputList
                          values={
                            Array.isArray(formState.config[fieldKey])
                              ? (formState.config[fieldKey] as string[])
                              : []
                          }
                          onChange={(values) => {
                            handleConfigChange(fieldKey, values);
                            // Clear validation error when user adds channels
                            if (
                              fieldKey === "channels" &&
                              configValidationErrors.channels
                            ) {
                              setConfigValidationErrors((prev) => {
                                const { channels, ...rest } = prev;
                                return rest;
                              });
                            }
                          }}
                          placeholder={
                            fieldKey === "channels" ||
                            fieldKey === "exclude_channels"
                              ? channelInputPlaceholder
                              : t("listInput.placeholder")
                          }
                          disabled={disableSlackChannelInput(fieldKey)}
                          error={!!configValidationErrors[fieldKey]}
                        />
                        {configValidationErrors[fieldKey] && (
                          <div className="mt-1">
                            <Text as="p" color="status-error-05">
                              {configValidationErrors[fieldKey]}
                            </Text>
                          </div>
                        )}
                      </>
                    ) : (
                      <div className="flex items-center justify-between gap-4 py-2">
                        <div className="flex-1">
                          <div className="mb-1">
                            <Text as="p" font="main-ui-action" color="text-04">
                              {richNodes(
                                <>
                                  {fieldKey
                                    .replace(/_/g, " ")
                                    .replace(/\b\w/g, (l) => l.toUpperCase())}
                                  {fieldSpec.required && (
                                    <span className="text-red-500 ms-1">*</span>
                                  )}
                                </>
                              )}
                            </Text>
                          </div>
                          {fieldSpec.description && (
                            <Text as="p" font="main-ui-muted" color="text-03">
                              {fieldSpec.description}
                            </Text>
                          )}
                        </div>
                        <Input
                          id={fieldKey}
                          type={fieldSpec.type === "int" ? "number" : "text"}
                          placeholder={
                            fieldSpec.example
                              ? String(fieldSpec.example)
                              : fieldSpec.description
                          }
                          value={
                            formState.config[fieldKey] !== undefined
                              ? String(formState.config[fieldKey])
                              : ""
                          }
                          onChange={(e) => {
                            const value =
                              fieldSpec.type === "int"
                                ? parseInt(e.target.value, 10)
                                : e.target.value;
                            handleConfigChange(fieldKey, value);
                          }}
                          className="w-96"
                          required={fieldSpec.required}
                        />
                      </div>
                    )}
                  </>
                )}
              </div>
            );
          }
        )}
      </>
    );
  };

  return (
    <div className="mx-auto w-[800px] pb-8">
      <BackButton routerOverride="/admin/indexing-status" />

      <div className="flex items-center justify-between h-16 pb-2 border-b border-neutral-200 dark:border-neutral-600">
        <div className="my-auto">
          <SourceIcon iconSize={32} sourceType={connector} />
        </div>

        <div className="ms-2 overflow-hidden text-ellipsis whitespace-nowrap flex-1 me-4">
          <div className="text-2xl font-bold text-text-default flex items-center gap-2">
            <span>
              {isEditMode
                ? t("title.edit", { name: sourceMetadata.displayName })
                : t("title.setup", { name: sourceMetadata.displayName })}
            </span>
            <Badge variant="outline" className="text-xs">
              {t("federatedBadge.label")}
            </Badge>
            <Tooltip
              tooltip={
                sourceMetadata.federatedTooltip || t("federatedTooltip.default")
              }
              side="bottom"
            >
              <Info className="cursor-help" size={16} />
            </Tooltip>
          </div>
        </div>

        {isEditMode && (
          <div className="ms-auto flex gap-x-2">
            <Dropdown>
              <Dropdown.Trigger asChild>
                <Button prominence="secondary" icon={SvgSettings}>
                  {t("manageButton.label")}
                </Button>
              </Dropdown.Trigger>
              <Dropdown.Data
                label={t("manageButton.label")}
                items={[
                  {
                    kind: "action",
                    id: "delete",
                    icon: SvgTrash,
                    danger: true,
                    disabled: isDeleting,
                    title: isDeleting
                      ? t("deleteItem.deleting")
                      : t("deleteItem.label"),
                    // The reason a row is disabled is its tooltip.
                    tooltip: isDeleting
                      ? t("deleteItem.inProgressTooltip")
                      : undefined,
                    onSelect: handleDeleteConnector,
                  },
                ]}
              />
            </Dropdown>
          </div>
        )}
      </div>

      <Title className="mb-2 mt-6" size="md">
        {t("configTitle.text")}
      </Title>

      <Card className="px-8 py-4">
        <CardContent className="p-0">
          <form onSubmit={handleSubmit}>
            <Text as="p" font="heading-section" color="text-05">
              {t("credentials.heading")}
            </Text>
            <Text as="p" font="main-ui-muted" color="text-05">
              {t("credentials.description")}
            </Text>
            <div className="space-y-4">{renderCredentialFields()}</div>
            <Divider />
            <Text as="p" font="heading-section" color="text-05">
              {t("configuration.heading")}
            </Text>
            <div className="space-y-4">{renderConfigFields()}</div>

            <div className="flex gap-2 pt-4 w-full justify-end">
              {submitMessage && (
                <div
                  className={`flex items-center gap-2 p-2 rounded-md ${
                    submitSuccess
                      ? "bg-green-50 text-green-700 border border-green-200"
                      : "bg-red-50 text-red-700 border border-red-200"
                  }`}
                >
                  {submitSuccess ? (
                    <Check size={16} />
                  ) : (
                    <AlertTriangle size={16} />
                  )}
                  <span className="text-sm">{submitMessage}</span>
                </div>
              )}

              <div className="ms-auto">
                <Button
                  type="button"
                  prominence="secondary"
                  onClick={handleValidateCredentials}
                  disabled={isValidating || !formState.schema}
                >
                  {isValidating
                    ? t("validateButton.validating")
                    : t("validateButton.label")}
                </Button>
              </div>
              <Button
                type="submit"
                disabled={isSubmitting || !formState.schema}
                icon={isSubmitting ? IconLoader : undefined}
              >
                {isSubmitting
                  ? isEditMode
                    ? t("submitButton.updating")
                    : t("submitButton.creating")
                  : isEditMode
                    ? t("submitButton.update")
                    : t("submitButton.create")}
              </Button>
            </div>
          </form>
        </CardContent>
      </Card>
    </div>
  );
}
