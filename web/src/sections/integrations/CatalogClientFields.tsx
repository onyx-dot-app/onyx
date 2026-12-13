"use client";

import { useTranslations } from "next-intl";
import { Button, Code, CopyButton, InputSwitch, Text } from "@opal/components";
import { Content, InputHorizontal, Section } from "@opal/layouts";
import { SvgExternalLink } from "@opal/icons";
import type {
  CatalogIntegrationView,
  CatalogEntryProduct,
} from "@/lib/integrations/types";
import CredentialFieldInputs from "@/sections/integrations/CredentialFieldInputs";

/** Without Onyx's own client, a catalog entry that needs a client asks for
 * the organization's own. */
export function ownClientRequired(entry: CatalogIntegrationView): boolean {
  return entry.needs_oauth_client && !entry.onyx_client_available;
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
  /** The keys of the products that are on, or that the form turns on. */
  productKeys: readonly string[];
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
}

/** The choice of the organization's own OAuth client for a catalog
 * integration, the vendor console steps and the fields of that client. */
export default function CatalogClientFields({
  entry,
  productKeys,
  ownClient,
  onOwnClientChange,
  values,
  onChange,
  disabled,
  missingClientId,
  hasClientSecret = false,
}: CatalogClientFieldsProps) {
  const t = useTranslations("admin.integrations.catalog");
  const savedSecret = useTranslations("admin.integrations.signIn.oauth")(
    "clientSecretSaved"
  );
  if (!entry.needs_oauth_client) return null;
  const required = ownClientRequired(entry);
  const apis = new Set(
    entry.products
      .filter((product) => productKeys.includes(product.key))
      .flatMap((product) => product.apis)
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
          {entry.setup_steps.length > 0 && (
            <ol className="list-decimal ps-5 space-y-2 font-secondary-body marker:text-text-03">
              {entry.setup_steps.map((step) => (
                <li key={step.text}>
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
                </li>
              ))}
            </ol>
          )}
          <CopyField
            label={t("steps.redirectUri")}
            copyLabel={t("steps.copyRedirectUri")}
            value={entry.redirect_uri}
          />
          {entry.enable_command && apis.size > 0 && (
            <CopyField
              label={t("steps.enableCommand")}
              copyLabel={t("steps.copyEnableCommand")}
              value={entry.enable_command.replace(
                "{apis}",
                [...apis].join(" ")
              )}
            />
          )}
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
}

/** A value to paste into the vendor's console, with its copy button. */
function CopyField({ label, copyLabel, value }: CopyFieldProps) {
  return (
    <Section gap={1} alignItems="stretch" height="auto">
      <Text as="p" font="secondary-body" color="text-03">
        {label}
      </Text>
      <Section
        flexDirection="row"
        justifyContent="start"
        alignItems="center"
        gap={1}
        height="auto"
      >
        <Section alignItems="stretch" height="auto" grow={1}>
          <Code showCopyButton={false} aria-label={label}>
            {value}
          </Code>
        </Section>
        <CopyButton
          size="sm"
          aria-label={copyLabel}
          getCopyText={() => value}
        />
      </Section>
    </Section>
  );
}
