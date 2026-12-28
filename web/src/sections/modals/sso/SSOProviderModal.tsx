"use client";

import { escapeMarkdown, markdown } from "@opal/utils";
import { IconLoader } from "@opal/loaders";
import { useMemo, useState } from "react";
import { Form, Formik, useField, useFormikContext } from "formik";
import { useTranslations } from "next-intl";
import * as Yup from "yup";
import {
  Button,
  Card,
  CopyButton,
  InputTypeInTag,
  Fold,
  type TagItem,
  Text,
} from "@opal/components";

import {
  InputDivider,
  InputErrorText,
  InputHorizontal,
  InputPadder,
  InputVertical,
  Section,
  toast,
} from "@opal/layouts";
import type {
  SSOProviderCreateRequest,
  SSOProviderResponse,
  SSOProviderType,
  SSOProviderUpdateRequest,
} from "@/lib/sso/types";
import {
  useNewSSOProviderRedirectUri,
  useSupportedSSOProviderTypes,
} from "@/lib/sso/hooks";
import { NEXT_PUBLIC_CLOUD_ENABLED } from "@/lib/constants";
import { createSSOProvider, updateSSOProvider } from "@/lib/sso/svc";
import SSODomainVerification from "@/sections/modals/sso/SSODomainVerification";
import {
  CONFIG_FIELDS_BY_TYPE,
  CREATABLE_SSO_PROVIDER_TYPES,
  isValidEmailDomain,
  SSO_PROVIDER_DETAILS,
  type SSOConfigField,
  type SSOTranslate,
} from "@/lib/sso/utils";
import PasswordInputTypeInField from "@/refresh-components/form/PasswordInputTypeInField";
import InputTypeInField from "@/refresh-components/form/InputTypeInField";
import InputTextAreaField from "@/refresh-components/form/InputTextAreaField";
import { InputSwitchField } from "@opal/form";
import { InputSingleSelect } from "@opal/components";
import { Modal } from "@opal/components";
import { useModalClose } from "@opal/components";

export interface SSOProviderModalProps {
  provider: SSOProviderResponse | null;
  onSaved: () => Promise<void>;
}

// Config values are keyed dynamically (config.<field name>), so they live in a
// nested map Formik addresses by path while the fixed fields stay typed.
interface SSOProviderFormValues {
  provider_type: SSOProviderType;
  name: string;
  display_name: string;
  config: Record<string, string | boolean | string[]>;
  allowed_email_domains: string[];
  // Malformed entries that the field rejected. Never sent. The form does not
  // submit while there is one, or a rejected entry would save as "no list".
  rejected_email_domains: string[];
}

// Every config key across all provider types (deduped by name, since provider
// types share field constants), so switching type in create mode never lands
// on an uncontrolled input.
const ALL_CONFIG_FIELDS: SSOConfigField[] = Array.from(
  new Map(
    CREATABLE_SSO_PROVIDER_TYPES.flatMap(
      (type) => CONFIG_FIELDS_BY_TYPE[type]
    ).map((field) => [field.name, field])
  ).values()
);

function configSchemaForType(fields: SSOConfigField[], t: SSOTranslate) {
  const shape: Record<string, Yup.AnySchema> = {};
  for (const field of fields) {
    if (field.kind === "switch") {
      shape[field.name] = Yup.boolean();
      continue;
    }
    if (field.kind === "chips") {
      shape[field.name] = Yup.array().of(Yup.string().required());
      continue;
    }
    shape[field.name] = field.optional
      ? Yup.string().optional()
      : Yup.string().required(
          t("modals.provider.validation.fieldRequired", {
            field: t(field.labelKey),
          })
        );
  }
  return Yup.object(shape);
}

function buildValidationSchema(t: SSOTranslate) {
  const configSchemaByType = Object.fromEntries(
    CREATABLE_SSO_PROVIDER_TYPES.map((type) => [
      type,
      configSchemaForType(CONFIG_FIELDS_BY_TYPE[type], t),
    ])
  );

  return Yup.object({
    provider_type: Yup.string()
      .oneOf(CREATABLE_SSO_PROVIDER_TYPES)
      .required(t("modals.provider.validation.providerTypeRequired")),
    name: Yup.string()
      .required(t("modals.provider.validation.nameRequired"))
      .matches(/^[a-z0-9-]+$/, t("modals.provider.validation.namePattern")),
    display_name: Yup.string().required(
      t("modals.provider.validation.displayNameRequired")
    ),
    // The whole config schema switches on the sibling provider_type (a when()
    // nested inside the config object cannot see parent keys, so per-field
    // conditions would silently never require anything). On edit the masked
    // value prefills, so "required" passes without re-entry.
    config: Yup.object().when(
      "provider_type",
      ([type], schema) => configSchemaByType[type as string] ?? schema
    ),
    // Cloud rejects an empty list (every address the IdP asserts would become a
    // billed seat), so require at least one domain there. Single-tenant leaves it
    // optional, where empty means every address may sign in.
    allowed_email_domains: NEXT_PUBLIC_CLOUD_ENABLED
      ? Yup.array()
          .of(Yup.string())
          .min(1, t("modals.provider.validation.emailDomainsMin"))
      : Yup.array().of(Yup.string()).optional(),
    rejected_email_domains: Yup.array()
      .of(Yup.string())
      .max(0, t("modals.provider.emailDomainsField.invalid")),
  });
}

// The backend masks every config string on read and restores any value sent
// back unchanged, so the form sends its current values as-is. Blank optional
// keys are omitted rather than sent as empty strings. InputSwitch values are always
// sent: the update endpoint overlays only the keys present, so turning a flag
// off must send an explicit false.
function buildConfig(
  providerType: SSOProviderType,
  values: SSOProviderFormValues
): Record<string, string | boolean | string[]> {
  const config: Record<string, string | boolean | string[]> = {};
  for (const field of CONFIG_FIELDS_BY_TYPE[providerType]) {
    if (field.kind === "switch") {
      config[field.name] = Boolean(values.config[field.name]);
      continue;
    }
    if (field.kind === "chips") {
      const raw = values.config[field.name];
      config[field.name] = Array.isArray(raw) ? raw : [];
      continue;
    }
    const raw = values.config[field.name];
    const str = typeof raw === "string" ? raw : "";
    const value = field.kind === "password" ? str : str.trim();
    if (field.optional && !value) {
      continue;
    }
    config[field.name] = value;
  }
  return config;
}

function initialConfig(
  config: Record<string, string | boolean | string[]>
): Record<string, string | boolean | string[]> {
  const initial: Record<string, string | boolean | string[]> = {};
  for (const field of ALL_CONFIG_FIELDS) {
    if (field.kind === "switch") {
      initial[field.name] = config[field.name] === true;
      continue;
    }
    if (field.kind === "chips") {
      const raw = config[field.name];
      initial[field.name] = Array.isArray(raw) ? raw : [];
      continue;
    }
    initial[field.name] = config[field.name] ?? "";
  }
  return initial;
}

interface TagListFieldProps {
  name: string;
  placeholder?: string;
  // Applied to each entry before dedupe/store (trim always runs first).
  transform?: (value: string) => string;
  // An entry that fails this becomes an error tag, kept in the form field
  // `rejectedName`. The schema refuses a submit while that field has an entry.
  validate?: (value: string) => boolean;
  rejectedName?: string;
}

// Formik-bound Opal InputTypeInTag for string[] values. Always writes an array, so
// clearing every tag stores [] rather than leaving the previous value.
function TagListField({
  name,
  placeholder,
  transform,
  validate,
  rejectedName,
}: TagListFieldProps) {
  const [field, meta, helpers] = useField<string[]>(name);
  const [rejectedField, rejectedMeta, rejectedHelpers] = useField<
    string[] | undefined
  >(rejectedName ?? `${name}__rejected`);
  const [input, setInput] = useState("");
  const rejected = rejectedField.value ?? [];
  const setRejected = (next: string[]) => void rejectedHelpers.setValue(next);
  const values = field.value ?? [];
  const tags: TagItem[] = [
    ...values.map((value) => ({ id: value, label: value })),
    ...rejected.map((value) => ({ id: value, label: value, error: true })),
  ];
  return (
    <>
      <InputTypeInTag
        tags={tags}
        onRemoveTag={(id) => {
          if (rejected.includes(id)) {
            setRejected(rejected.filter((value) => value !== id));
            return;
          }
          void helpers.setValue(values.filter((value) => value !== id));
        }}
        onAdd={(value) => {
          const entry = transform ? transform(value.trim()) : value.trim();
          if (entry && validate && !validate(entry)) {
            if (!rejected.includes(entry)) setRejected([...rejected, entry]);
          } else if (entry && !values.includes(entry)) {
            void helpers.setValue([...values, entry]);
          }
          setInput("");
        }}
        value={input}
        onChange={setInput}
        placeholder={placeholder}
      />
      {typeof meta.error === "string" && (
        <InputErrorText>{meta.error}</InputErrorText>
      )}
      {typeof rejectedMeta.error === "string" && (
        <InputErrorText>{rejectedMeta.error}</InputErrorText>
      )}
    </>
  );
}

function ConfigInput({ field }: { field: SSOConfigField }) {
  const t = useTranslations("admin.ssoProviders");
  const { initialValues } = useFormikContext<SSOProviderFormValues>();
  const name = `config.${field.name}`;
  const placeholder = field.placeholderKey
    ? t(field.placeholderKey)
    : undefined;
  if (field.kind === "switch") {
    return <InputSwitchField name={name} />;
  }
  if (field.kind === "chips") {
    return <TagListField name={name} placeholder={placeholder} />;
  }
  if (field.kind === "textarea") {
    return <InputTextAreaField name={name} placeholder={placeholder} />;
  }
  if (field.kind === "password") {
    // On edit, the initial value is the backend's masked stored secret.
    const stored = initialValues.config[field.name];
    return (
      <PasswordInputTypeInField
        name={name}
        placeholder={placeholder}
        existingValue={
          typeof stored === "string" && stored ? stored : undefined
        }
      />
    );
  }
  return <InputTypeInField name={name} placeholder={placeholder} />;
}

interface RedirectUriFieldProps {
  provider: SSOProviderResponse | null;
}

/**
 * The URI to allowlist at the identity provider. A saved provider has its
 * own. A new one shows the URI that its type and name give, from the first
 * character of the name.
 */
function RedirectUriField({ provider }: RedirectUriFieldProps) {
  const t = useTranslations("admin.ssoProviders");
  const { values } = useFormikContext<SSOProviderFormValues>();
  const preview = useNewSSOProviderRedirectUri(
    values.provider_type,
    provider ? "" : values.name
  );
  const uri = provider?.redirect_uri ?? preview;
  // The last URI stays in place while the field animates out.
  const [shownUri, setShownUri] = useState(uri);
  if (uri && uri !== shownUri) setShownUri(uri);

  const label =
    values.provider_type === "SAML"
      ? t("modals.provider.redirectField.acsLabel")
      : t("modals.provider.redirectField.redirectUriLabel");

  return (
    <Fold open={!!uri}>
      {/* The space over the field is inside the fold, so a closed fold adds
          none. */}
      <Section padding={[4, 0, 0, 0]} alignItems="stretch" height="fit">
        <InputVertical
          title={label}
          subDescription={t("modals.provider.redirectField.description")}
          withLabel
        >
          <Section
            flexDirection="row"
            alignItems="center"
            justifyContent="between"
            height="fit"
            gap={2}
          >
            <div className="min-w-0 break-all">
              <Text font="main-ui-mono" color="text-04" as="span">
                {shownUri}
              </Text>
            </div>
            <CopyButton
              getCopyText={() => shownUri ?? ""}
              size="sm"
              tooltip={t("modals.provider.redirectField.copyTooltip", {
                label,
              })}
            />
          </Section>
        </InputVertical>
      </Section>
    </Fold>
  );
}

export function SSOProviderModal({ provider, onSaved }: SSOProviderModalProps) {
  const t = useTranslations("admin.ssoProviders");
  const onClose = useModalClose();
  const isEditing = provider !== null;
  const { providerTypes, isLoading: providerTypesLoading } =
    useSupportedSSOProviderTypes();
  const validationSchema = useMemo(() => buildValidationSchema(t), [t]);

  const initialValues: SSOProviderFormValues = {
    provider_type: provider?.provider_type ?? "GOOGLE_OAUTH",
    name: provider?.name ?? "",
    display_name: provider?.display_name ?? "",
    config: initialConfig(provider?.config ?? {}),
    allowed_email_domains: provider?.allowed_email_domains ?? [],
    rejected_email_domains: [],
  };

  async function handleSubmit(
    values: SSOProviderFormValues,
    { setSubmitting }: { setSubmitting: (isSubmitting: boolean) => void }
  ) {
    const providerType = values.provider_type;
    const config = buildConfig(providerType, values);
    try {
      if (!isEditing) {
        const request: SSOProviderCreateRequest = {
          name: values.name.trim(),
          display_name: values.display_name.trim(),
          provider_type: providerType,
          config,
          allowed_email_domains: values.allowed_email_domains,
        };
        await createSSOProvider(request);
      } else {
        const request: SSOProviderUpdateRequest = {
          display_name: values.display_name.trim(),
          allowed_email_domains: values.allowed_email_domains,
          config,
        };
        await updateSSOProvider(provider.id, request);
      }
      await onSaved();
      onClose?.();
    } catch (error) {
      toast.error(
        error instanceof Error ? error.message : t("toasts.unexpectedError")
      );
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <Modal open onOpenChange={onClose}>
      <Modal.Content width="md" height="full" preventAccidentalClose>
        <Formik<SSOProviderFormValues>
          initialValues={initialValues}
          validationSchema={validationSchema}
          onSubmit={handleSubmit}
          enableReinitialize
        >
          {({
            values,
            setFieldValue,
            errors,
            touched,
            isSubmitting,
            dirty,
            isValid,
          }) => {
            const providerType = values.provider_type;
            const providerTypeIcon = SSO_PROVIDER_DETAILS[providerType].icon;

            return (
              // flex-col fills the fixed-height Content so Modal.Body scrolls
              // while the header and footer stay pinned.
              <Form className="flex min-h-0 flex-1 flex-col">
                <Modal.Header
                  icon={providerTypeIcon}
                  title={
                    isEditing
                      ? markdown(
                          t("modals.provider.header.editTitle", {
                            name: escapeMarkdown(provider.display_name),
                          })
                        )
                      : t("modals.provider.header.createTitle")
                  }
                  description={
                    isEditing
                      ? t("modals.provider.header.editDescription")
                      : t("modals.provider.header.createDescription")
                  }
                  onClose={onClose}
                />

                <Modal.Body padding={2} gap={0}>
                  <InputPadder>
                    <Section gap={4} alignItems="stretch" height="fit">
                      <InputVertical
                        title={t("modals.provider.providerTypeField.title")}
                        subDescription={t(
                          "modals.provider.providerTypeField.description"
                        )}
                        withLabel="provider_type"
                        disabled={isEditing}
                        disabledTooltip={t(
                          "modals.provider.providerTypeField.lockedTooltip"
                        )}
                      >
                        <InputSingleSelect
                          value={values.provider_type}
                          // A provider always has a type: a second click on
                          // the selected type keeps it.
                          defaultOption={values.provider_type}
                          onValueChange={(value) => {
                            void setFieldValue("provider_type", value);
                          }}
                          disabled={isEditing || providerTypesLoading}
                          isError={Boolean(
                            touched.provider_type && errors.provider_type
                          )}
                          placeholder={t(
                            "modals.provider.providerTypeField.placeholder"
                          )}
                          options={providerTypes.map((type) => {
                            const detail = SSO_PROVIDER_DETAILS[type];
                            return {
                              value: type,
                              title: detail.label,
                              description: t(detail.descriptionKey),
                              icon: detail.icon,
                            };
                          })}
                        />
                      </InputVertical>
                    </Section>
                  </InputPadder>

                  {/* What identifies the provider, and the URI that its
                      name gives. */}
                  <Card color="background-tint-00" border="none" padding={2}>
                    <Section gap={4} alignItems="stretch" height="fit">
                      <Section gap={0} alignItems="stretch" height="fit">
                        <InputVertical
                          title={t("modals.provider.nameField.title")}
                          subDescription={t(
                            "modals.provider.nameField.description"
                          )}
                          withLabel="name"
                          disabled={isEditing}
                          disabledTooltip={t(
                            "modals.provider.nameField.lockedTooltip"
                          )}
                        >
                          <InputTypeInField
                            name="name"
                            placeholder={t(
                              "modals.provider.nameField.placeholder"
                            )}
                          />
                        </InputVertical>
                        <RedirectUriField provider={provider} />
                      </Section>

                      <InputVertical
                        title={t("modals.provider.displayNameField.title")}
                        subDescription={t(
                          "modals.provider.displayNameField.description"
                        )}
                        withLabel="display_name"
                      >
                        <InputTypeInField
                          name="display_name"
                          placeholder={t(
                            "modals.provider.displayNameField.placeholder"
                          )}
                        />
                      </InputVertical>
                    </Section>
                  </Card>

                  <InputDivider />

                  {/* The provider's own settings are one group. The card and
                      its inputs give 0.5rem each, as InputPadder does for the
                      inputs outside it. */}
                  <Card color="background-tint-00" border="none" padding={2}>
                    <Section gap={4} alignItems="stretch" height="fit">
                      {CONFIG_FIELDS_BY_TYPE[providerType].map((field) => {
                        const title = t(field.labelKey);
                        const suffix = field.optional ? "optional" : undefined;
                        // A switch is beside its title, not below it.
                        return field.kind === "switch" ? (
                          <InputHorizontal
                            key={field.name}
                            title={title}
                            suffix={suffix}
                            description={t(field.descriptionKey)}
                            withLabel={`config.${field.name}`}
                          >
                            <ConfigInput field={field} />
                          </InputHorizontal>
                        ) : (
                          <InputVertical
                            key={field.name}
                            title={title}
                            suffix={suffix}
                            subDescription={t(field.descriptionKey)}
                            withLabel={`config.${field.name}`}
                          >
                            <ConfigInput field={field} />
                          </InputVertical>
                        );
                      })}
                    </Section>
                  </Card>

                  <InputDivider />

                  <InputPadder>
                    <Section gap={4} alignItems="stretch" height="fit">
                      <InputVertical
                        title={t("modals.provider.emailDomainsField.title")}
                        suffix={
                          NEXT_PUBLIC_CLOUD_ENABLED
                            ? undefined
                            : t(
                                "modals.provider.emailDomainsField.recommendedSuffix"
                              )
                        }
                        subDescription={
                          NEXT_PUBLIC_CLOUD_ENABLED
                            ? t("modals.provider.emailDomainsField.description")
                            : t(
                                "modals.provider.emailDomainsField.optionalDescription"
                              )
                        }
                        withLabel
                      >
                        <TagListField
                          name="allowed_email_domains"
                          placeholder={t(
                            "modals.provider.emailDomainsField.placeholder"
                          )}
                          transform={(value) => value.toLowerCase()}
                          validate={isValidEmailDomain}
                          rejectedName="rejected_email_domains"
                        />
                      </InputVertical>

                      {NEXT_PUBLIC_CLOUD_ENABLED && (
                        <SSODomainVerification
                          domains={values.allowed_email_domains}
                        />
                      )}
                    </Section>
                  </InputPadder>
                </Modal.Body>

                <Modal.Footer>
                  <Button
                    prominence="secondary"
                    type="button"
                    onClick={onClose}
                  >
                    {t("modals.provider.cancelButton.label")}
                  </Button>
                  <Button
                    type="submit"
                    disabled={isSubmitting || !isValid || !dirty}
                    tooltip={
                      isSubmitting
                        ? undefined
                        : !dirty
                          ? t("modals.provider.submitButton.noChangesTooltip")
                          : !isValid
                            ? t("modals.provider.submitButton.invalidTooltip")
                            : undefined
                    }
                    icon={isSubmitting ? IconLoader : undefined}
                  >
                    {isEditing
                      ? t("modals.provider.submitButton.updateLabel")
                      : t("modals.provider.submitButton.createLabel")}
                  </Button>
                </Modal.Footer>
              </Form>
            );
          }}
        </Formik>
      </Modal.Content>
    </Modal>
  );
}
