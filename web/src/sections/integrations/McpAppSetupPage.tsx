"use client";

import { useEffect, useState } from "react";
import { useTranslations } from "next-intl";
import {
  BasicModalFooter,
  Button,
  Card,
  Code,
  Collapsible,
  CopyButton,
  InputCheckbox,
  InputSingleSelect,
  InputSwitch,
  InputTypeIn,
  Text,
} from "@opal/components";
import {
  Content,
  InputHorizontal,
  InputVertical,
  Section,
  toast,
} from "@opal/layouts";
import { SvgExternalLink } from "@opal/icons";
import { useNavigation, usePathname } from "@opal/navigation";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import {
  useMcpApps,
  useRefreshIntegrationLists,
} from "@/lib/integrations/hooks";
import { createIntegration } from "@/lib/integrations/svc";
import type { IntegrationAvailability, McpApp } from "@/lib/integrations/types";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { Permission } from "@/lib/types";
import { integrationDetailHref } from "@/lib/integrations/utils";
import CustomizePanel, {
  CreatePage,
} from "@/sections/customize/CustomizePanel";
import { useListCrumb } from "@/sections/customize/useListCrumb";
import CredentialFieldInputs from "@/sections/integrations/CredentialFieldInputs";
import {
  AVAILABILITIES,
  useIntegrationPolicyOptions,
} from "@/sections/integrations/IntegrationAccessSetting";
import { useIntegrationStateCopy } from "@/sections/integrations/integrationLabels";
import { DEFAULT_SIGN_IN, signInPayload } from "@/sections/integrations/signIn";

interface McpAppSetupPageProps {
  appKey: string;
}

/** The admin setup page of an app of the catalog. */
export default function McpAppSetupPage({ appKey }: McpAppSetupPageProps) {
  const t = useTranslations("admin.integrations.mcpApps");
  const stateCopy = useIntegrationStateCopy();
  const navigation = useNavigation();
  const pathname = usePathname();
  const listCrumb = useListCrumb("integrations");
  const { data, error, isLoading } = useMcpApps("admin");
  const app = data?.find((candidate) => candidate.key === appKey);
  const integrationId = app?.integration_id ?? null;
  // The integration that the form created. The form opens it on the tab that
  // it needs, and the pathname follows that navigation later.
  const [createdId, setCreatedId] = useState<number | null>(null);
  // An app is set up once: its setup link opens the integration.
  useEffect(() => {
    if (integrationId === null || integrationId === createdId) return;
    const href = integrationDetailHref(integrationId);
    if (pathname !== href) navigation.go(href, { replace: true });
  }, [integrationId, createdId, pathname, navigation]);
  if (app && integrationId === null && app.can_set_up)
    return <McpAppSetupForm app={app} onCreated={setCreatedId} />;
  return (
    <CustomizePanel
      trail={[listCrumb]}
      title={t("title", { name: app?.name ?? appKey })}
      loading={isLoading || integrationId !== null}
      error={
        error
          ? t("loadFailed")
          : app
            ? (stateCopy.memberReason(app.access) ?? t("notFound"))
            : false
      }
      notFound={data && !app && t("notFound")}
    />
  );
}

interface McpAppSetupFormProps {
  app: McpApp;
  onCreated: (integrationId: number) => void;
}

/** The products, the vendor console steps, the OAuth client and the access
 * of one app. On a deployment with Onyx's own client, the client is under
 * Advanced; without it, an app that needs a client asks for one. */
function McpAppSetupForm({ app, onCreated }: McpAppSetupFormProps) {
  const t = useTranslations("admin.integrations.mcpApps");
  const stateCopy = useIntegrationStateCopy();
  const navigation = useNavigation();
  const listCrumb = useListCrumb("integrations");
  const refreshIntegrationLists = useRefreshIntegrationLists();
  const accessOptions = useIntegrationPolicyOptions();
  const { isGlobalHolder } = usePermissionAuthority(Permission.MANAGE_ACTIONS);
  const [ownClient, setOwnClient] = useState(
    app.needs_oauth_client && !app.onyx_client_available
  );
  const [client, setClient] = useState<Record<string, string>>({});
  const [enabled, setEnabled] = useState<Record<string, boolean>>(() =>
    Object.fromEntries(
      app.products.map((product) => [
        product.key,
        product.default_on && product.allowed,
      ])
    )
  );
  // Server URLs that the admin changed, by product.
  const [urls, setUrls] = useState<Record<string, string>>({});
  const [access, setAccess] = useState<IntegrationAvailability>("available");
  const [showErrors, setShowErrors] = useState(false);
  const [busy, setBusy] = useState(false);

  // The organization's own client can serve each product.
  const allowed = (product: McpApp["products"][number]) =>
    ownClient || product.allowed;
  const clientId = client.client_id?.trim() ?? "";
  const missingClient = ownClient && !clientId;
  const noProduct = !app.products.some(
    (product) => enabled[product.key] && allowed(product)
  );

  async function submit() {
    setShowErrors(true);
    if (missingClient || noProduct) return;
    setBusy(true);
    try {
      const signIn = signInPayload({
        ...DEFAULT_SIGN_IN,
        authMode: "individual",
        authMethod: "oauth2",
        providerMode: "discovery",
        clientId,
        clientSecret: client.client_secret ?? "",
      });
      const created = await createIntegration({
        // A scoped manager's integration starts Off, given to the manager.
        state: isGlobalHolder ? access : undefined,
        name: app.name,
        description: app.description,
        ...signIn,
        // No client: Onyx's own client, or a client that the sign-in
        // registers.
        oauth_client: ownClient ? signIn.oauth_client : null,
        config: {
          shape: "mcp_server",
          mcp_app: app.key,
          products: app.products.map((product) => ({
            key: product.key,
            enabled: !!enabled[product.key] && allowed(product),
            url: urls[product.key]?.trim() || undefined,
          })),
        },
      });
      toast.success(t("created", { name: created.name }));
      onCreated(created.id);
      navigation.go(
        integrationDetailHref(
          created.id,
          created.setup_reason !== null ? "configuration" : "actions"
        )
      );
      await refreshIntegrationLists();
    } catch (error) {
      toast.error(
        error instanceof Error && error.message
          ? error.message
          : t("createFailed", { name: app.name })
      );
      setBusy(false);
    }
  }

  const steps = (
    <Section gap={4} alignItems="stretch" height="auto">
      {app.setup_steps.length > 0 && (
        <ol className="list-decimal ps-5 space-y-2 font-secondary-body marker:text-text-03">
          {app.setup_steps.map((step) => (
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
        value={app.redirect_uri}
      />
      {app.enable_command && (
        <CopyField
          label={t("steps.enableCommand")}
          copyLabel={t("steps.copyEnableCommand")}
          value={app.enable_command}
        />
      )}
      <CredentialFieldInputs
        fields={[
          { key: "client_id", label: t("client.id"), secret: false },
          { key: "client_secret", label: t("client.secret"), secret: true },
        ]}
        values={client}
        onChange={setClient}
        disabled={busy}
        error={(field) =>
          showErrors && field.key === "client_id" && missingClient
            ? t("client.required")
            : undefined
        }
      />
    </Section>
  );

  const body = (
    <>
      {app.products.length > 1 && (
        <Card padding={4}>
          <Section gap={3} alignItems="stretch" height="auto">
            <Content
              font="main-ui-action"
              title={t("products.title")}
              description={t("products.description")}
            />
            {app.products.map((product) => (
              <InputHorizontal
                key={product.key}
                withLabel
                center
                title={product.name}
                description={
                  allowed(product)
                    ? undefined
                    : (stateCopy.productReason(product.reason) ?? undefined)
                }
                disabled={busy || !allowed(product)}
              >
                <InputCheckbox
                  aria-label={product.name}
                  checked={!!enabled[product.key] && allowed(product)}
                  onCheckedChange={(checked) =>
                    setEnabled((current) => ({
                      ...current,
                      [product.key]: checked,
                    }))
                  }
                />
              </InputHorizontal>
            ))}
            {showErrors && noProduct && (
              <Text as="p" font="secondary-body" color="status-error-05">
                {t("products.required")}
              </Text>
            )}
          </Section>
        </Card>
      )}
      {app.needs_oauth_client && !app.onyx_client_available && (
        <Card padding={4}>
          <Section gap={4} alignItems="stretch" height="auto">
            <Content
              font="main-ui-action"
              title={t("steps.title")}
              description={t("steps.description")}
            />
            {steps}
          </Section>
        </Card>
      )}
      {isGlobalHolder && (
        <Card padding={4}>
          <InputVertical
            title={t("access.title")}
            description={t("access.description")}
          >
            <InputSingleSelect
              placeholder={t("access.title")}
              value={access}
              defaultOption="available"
              disabled={busy}
              options={accessOptions}
              onValueChange={(value) => {
                const next = AVAILABILITIES.find((state) => state === value);
                if (next) setAccess(next);
              }}
            />
          </InputVertical>
        </Card>
      )}
      <Collapsible title={t("advanced")}>
        <Section gap={4} alignItems="stretch" height="auto">
          {app.needs_oauth_client && app.onyx_client_available && (
            <>
              <InputHorizontal
                withLabel
                title={t("ownClient.title")}
                description={t("ownClient.description")}
                disabled={busy}
              >
                <InputSwitch
                  aria-label={t("ownClient.title")}
                  checked={ownClient}
                  onCheckedChange={setOwnClient}
                />
              </InputHorizontal>
              {ownClient && steps}
            </>
          )}
          <Content
            font="main-ui-action"
            title={t("urls.title")}
            description={t("urls.description")}
          />
          {app.products.map((product) => (
            <InputVertical key={product.key} title={product.name}>
              <InputTypeIn
                aria-label={t("urls.label", { name: product.name })}
                placeholder={product.url}
                value={urls[product.key] ?? product.url}
                variant={busy ? "disabled" : "primary"}
                onChange={(event) =>
                  setUrls((current) => ({
                    ...current,
                    [product.key]: event.target.value,
                  }))
                }
              />
            </InputVertical>
          ))}
        </Section>
      </Collapsible>
    </>
  );

  return (
    <CreatePage
      trail={[listCrumb]}
      canLeave={() => !busy}
      parts={{
        title: t("title", { name: app.name }),
        description: app.description,
        body,
        footer: (
          <BasicModalFooter
            cancel={
              <Button
                prominence="secondary"
                disabled={busy}
                onClick={() => navigation.go(ADMIN_ROUTES.INTEGRATIONS.path)}
              >
                {t("cancel")}
              </Button>
            }
            submit={
              <Button disabled={busy} onClick={() => void submit()}>
                {busy ? t("submitting") : t("submit")}
              </Button>
            }
          />
        ),
      }}
    />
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
