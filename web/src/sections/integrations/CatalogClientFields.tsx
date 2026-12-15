"use client";

import { useTranslations } from "next-intl";
import {
  Button,
  CopyButton,
  InputSwitch,
  InputTypeIn,
  Text,
} from "@opal/components";
import { Content, InputHorizontal, Section } from "@opal/layouts";
import { SvgExternalLink } from "@opal/icons";
import type {
  CatalogIntegrationView,
  CatalogEntryProduct,
} from "@/lib/integrations/types";
import CredentialFieldInputs from "@/sections/integrations/CredentialFieldInputs";
import { useCatalogSignInScopes } from "@/lib/integrations/hooks";

/** Without Onyx's own client, a catalog entry that needs a client asks for
 * the organization's own. */
export function ownClientRequired(entry: CatalogIntegrationView): boolean {
  return entry.needs_oauth_client && !entry.onyx_client_available;
}

/** Whether the setup page shows the entry's console steps: an entry that
 * needs a client, or one whose vendor has steps for an admin. */
export function showsCatalogSetup(entry: CatalogIntegrationView): boolean {
  return entry.needs_oauth_client || entry.setup_steps.length > 0;
}

/** Whether a product of the catalog entry can be on. The organization's
 * own client serves each product; the default client serves the products
 * that the catalog allows. */
export function productAllowed(
  product: Pick<CatalogEntryProduct, "allowed">,
  ownClient: boolean
): boolean {
  return ownClient || product.allowed;
}

interface CatalogClientFieldsProps {
  entry: CatalogIntegrationView;
  /** The organization's own client signs in. */
  ownClient: boolean;
  onOwnClientChange: (ownClient: boolean) => void;
  /** `client_id` and `client_secret`. */
  values: Record<string, string>;
  onChange: (values: Record<string, string>) => void;
  disabled: boolean;
  /** Show that the client ID is missing. */
  missingClientId: boolean;
  /** A secret is saved: an empty secret field keeps it. */
  hasClientSecret?: boolean;
  /** The keys of the products that are selected: the sign-in asks for
   * their scopes. */
  selectedProducts: ReadonlySet<string>;
}

/** The choice of the organization's own OAuth client for a catalog
 * integration, the vendor console steps and the fields of that client. A
 * step shows the value that it names (`shows`), with a copy button. */
export default function CatalogClientFields({
  entry,
  ownClient,
  onOwnClientChange,
  values,
  onChange,
  disabled,
  missingClientId,
  hasClientSecret = false,
  selectedProducts,
}: CatalogClientFieldsProps) {
  const t = useTranslations("admin.integrations.catalog");
  const savedSecret = useTranslations("admin.integrations.signIn.oauth")(
    "clientSecretSaved"
  );
  const required = ownClientRequired(entry);
  const scopes = useCatalogSignInScopes(
    entry.key,
    entry.products
      .map((product) => product.key)
      .filter((key) => selectedProducts.has(key)),
    entry.needs_oauth_client &&
      (required || ownClient) &&
      entry.setup_steps.some((step) => step.shows === "scopes")
  );
  if (!showsCatalogSetup(entry)) return null;
  const stepValues = {
    redirect_uri: (
      <CopyField
        label={t("steps.redirectUri")}
        copyLabel={t("steps.copyRedirectUri")}
        value={entry.redirect_uri}
      />
    ),
    enable_command: entry.enable_command && (
      <CopyField
        label={t("steps.enableCommand")}
        copyLabel={t("steps.copyEnableCommand")}
        value={entry.enable_command}
      />
    ),
    scopes: scopes.error ? (
      <Text as="p" font="secondary-body" color="status-error-05">
        {t("steps.scopesFailed")}
      </Text>
    ) : scopes.data ? (
      <CopyField
        label={t("steps.scopes")}
        copyLabel={t("steps.copyScopes")}
        value={scopes.data.join(", ")}
        copyText={scopes.data.join(",")}
      />
    ) : (
      scopes.isLoading && (
        <Text as="p" font="secondary-body" color="text-03">
          {t("steps.scopesLoading")}
        </Text>
      )
    ),
  };
  const steps = entry.setup_steps.length > 0 && (
    <ol className="list-decimal ps-5 space-y-2 font-secondary-body marker:text-text-03">
      {entry.setup_steps.map((step) => (
        <li key={step.text}>
          <Section gap={2} alignItems="stretch" height="auto">
            <Section
              flexDirection="row"
              justifyContent="between"
              alignItems="center"
              gap={2}
              height="auto"
            >
              <Text font="secondary-body" color="text-04">
                {step.text}
              </Text>
              {step.url && (
                <Button
                  size="sm"
                  prominence="tertiary"
                  rightIcon={SvgExternalLink}
                  href={step.url}
                  target="_blank"
                >
                  {t("steps.open")}
                </Button>
              )}
            </Section>
            {step.shows && stepValues[step.shows]}
          </Section>
        </li>
      ))}
    </ol>
  );
  if (!entry.needs_oauth_client)
    return (
      <Section gap={4} alignItems="stretch" height="auto">
        <Content
          font="main-ui-action"
          title={t("steps.beforeConnectTitle")}
          description={t("steps.beforeConnectDescription", {
            name: entry.name,
          })}
        />
        {steps}
      </Section>
    );
  return (
    <Section gap={4} alignItems="stretch" height="auto">
      {required ? (
        <Content
          font="main-ui-action"
          title={t("steps.title")}
          description={t("steps.description")}
        />
      ) : (
        <InputHorizontal
          withLabel
          title={t("ownClient.title")}
          description={t("ownClient.description")}
          disabled={disabled}
        >
          <InputSwitch
            aria-label={t("ownClient.title")}
            checked={ownClient}
            disabled={disabled}
            onCheckedChange={onOwnClientChange}
          />
        </InputHorizontal>
      )}
      {(required || ownClient) && (
        <>
          {steps}
          <CredentialFieldInputs
            fields={[
              { key: "client_id", label: t("client.id"), secret: false },
              { key: "client_secret", label: t("client.secret"), secret: true },
            ]}
            values={values}
            onChange={onChange}
            disabled={disabled}
            error={(field) =>
              missingClientId && field.key === "client_id"
                ? t("client.required")
                : undefined
            }
            placeholder={(field) =>
              hasClientSecret && field.key === "client_secret"
                ? savedSecret
                : undefined
            }
          />
        </>
      )}
    </Section>
  );
}

interface CopyFieldProps {
  label: string;
  copyLabel: string;
  value: string;
  /** What the copy button copies, when it differs from the shown value. */
  copyText?: string;
}

/** A value to paste into the vendor's console: one read-only line that
 * ends with an ellipsis when it is too long, with its copy button inside. */
export function CopyField({
  label,
  copyLabel,
  value,
  copyText = value,
}: CopyFieldProps) {
  return (
    <Section gap={1} alignItems="stretch" height="auto">
      <Text as="p" font="secondary-body" color="text-03">
        {label}
      </Text>
      <InputTypeIn
        aria-label={label}
        variant="readOnly"
        monospace
        value={value}
        rightChildren={
          <CopyButton
            size="sm"
            aria-label={copyLabel}
            getCopyText={() => copyText}
          />
        }
      />
    </Section>
  );
}
