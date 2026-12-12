"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import {
  BasicModalFooter,
  Button,
  Card,
  Collapsible,
  InputCheckbox,
  InputChoice,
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
import { IconLoader } from "@opal/loaders";
import { useNavigation } from "@opal/navigation";
import {
  browseIntegrationCatalogHref,
  customizeTabHref,
  integrationHref,
} from "@/lib/customize/paths";
import { connectWithOAuth } from "@/lib/integrations/connect";
import {
  useIntegrationCatalog,
  useRefreshIntegrationLists,
} from "@/lib/integrations/hooks";
import {
  createIntegration,
  startOrganizationOAuth,
  startUserOAuth,
} from "@/lib/integrations/svc";
import type {
  AuthMethod,
  CatalogEntry,
  IntegrationAvailability,
} from "@/lib/integrations/types";
import {
  isSilentOAuthOutcome,
  oauthErrorMessage,
  opensOAuthInSystemBrowser,
} from "@/lib/oauth/launch";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { Permission } from "@/lib/types";
import {
  integrationDetailHref,
  withConnectionTest,
} from "@/lib/integrations/utils";
import CustomizePanel, {
  CreatePage,
} from "@/sections/customize/CustomizePanel";
import { useListCrumb } from "@/sections/customize/useListCrumb";
import CatalogClientFields, {
  ownClientRequired,
  productAllowed,
} from "@/sections/integrations/CatalogClientFields";
import { catalogLogo } from "@/sections/integrations/integrationLogo";
import { useIntegrationStateCopy } from "@/sections/integrations/integrationLabels";
import { AudienceCard } from "@/sections/integrations/IntegrationAccessSetting";
import IntegrationNameField from "@/sections/integrations/IntegrationNameField";
import IntegrationSignInCard from "@/sections/integrations/IntegrationSignInFields";
import {
  DEFAULT_SIGN_IN,
  signInPayload,
  type SignInDraft,
} from "@/sections/integrations/signIn";

/** A catalog app signs in with OAuth, by each user or one account. */
const CATALOG_SIGN_IN_METHODS: readonly AuthMethod[] = ["oauth2"];

interface CatalogSetupPageProps {
  catalogKey: string;
  /** Admin sets up for the organization; Customize sets up the user's own. */
  from: "admin" | "customize";
}

/** The setup page of a catalog entry. Each visit sets up a new integration
 * from the entry, also when the organization has one already: in Customize,
 * the user's own, for a manager too. */
export default function CatalogSetupPage({
  catalogKey,
  from,
}: CatalogSetupPageProps) {
  const t = useTranslations("admin.integrations.catalog");
  const listCrumb = useListCrumb("integrations");
  const own = from === "customize";
  const { data, error, isLoading } = useIntegrationCatalog();
  const entry = data?.find((candidate) => candidate.key === catalogKey);
  if (entry && (own ? entry.can_set_up_personally : entry.can_set_up))
    return <CatalogSetupForm entry={entry} own={own} />;
  return (
    <CustomizePanel
      trail={[listCrumb]}
      title={t("title", { name: entry?.name ?? catalogKey })}
      loading={isLoading}
      error={
        error
          ? t("loadFailed")
          : entry
            ? own && entry.needs_oauth_client
              ? t("askAdmin", { name: entry.name })
              : t("cannotSetUp")
            : false
      }
      notFound={data && !entry && t("notFound")}
    />
  );
}

interface CatalogSetupFormProps {
  entry: CatalogEntry;
  /** The user's own private integration, through the member routes. */
  own: boolean;
}

/** The second screen of the add flow for one entry: the name, the sign-in
 * with its OAuth client, the products, who can use it, and the server URLs
 * under More options. The user's own integration gets only the products,
 * and its button sets it up and signs in. */
function CatalogSetupForm({ entry, own }: CatalogSetupFormProps) {
  const t = useTranslations("admin.integrations.catalog");
  const addCopy = useTranslations("admin.integrations.add");
  const organizationCopy = useTranslations(
    "admin.integrations.detail.configuration.organization"
  );
  const connectionCopy = useTranslations("plugins.member.connection");
  const oauthCopy = useTranslations("admin.credentials.oauth.signIn");
  const stateCopy = useIntegrationStateCopy();
  const navigation = useNavigation();
  const listCrumb = useListCrumb("integrations");
  const refreshIntegrationLists = useRefreshIntegrationLists();
  const { isGlobalHolder, isScopedManager } = usePermissionAuthority(
    Permission.MANAGE_ACTIONS
  );
  const [name, setName] = useState(entry.name);
  const [signIn, setSignIn] = useState<SignInDraft>({
    ...DEFAULT_SIGN_IN,
    authMode: "individual",
    authMethod: "oauth2",
    providerMode: "discovery",
  });
  const [ownClient, setOwnClient] = useState(
    () => !own && ownClientRequired(entry)
  );
  const [client, setClient] = useState<Record<string, string>>({});
  const [enabled, setEnabled] = useState<Record<string, boolean>>(() =>
    Object.fromEntries(
      entry.products.map((product) => [
        product.key,
        product.default_on && product.allowed,
      ])
    )
  );
  // Server URLs that the admin changed, by product.
  const [urls, setUrls] = useState<Record<string, string>>({});
  const [access, setAccess] =
    useState<Extract<IntegrationAvailability, "off" | "available">>(
      "available"
    );
  const [showErrors, setShowErrors] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const clientId = client.client_id?.trim() ?? "";
  const missingClient = ownClient && !clientId;
  const noProduct = !entry.products.some(
    (product) => enabled[product.key] && productAllowed(product, ownClient)
  );

  async function submit() {
    setShowErrors(true);
    setError(null);
    if (!name.trim() || missingClient || noProduct) return;
    // The sign-in tab opens from the click, before the awaits: the user's
    // own sign-in, or the vendor's consent for one account.
    const signsIn = own || signIn.authMode === "shared";
    const inSystemBrowser = opensOAuthInSystemBrowser();
    const popup =
      signsIn && !inSystemBrowser ? window.open("about:blank", "_blank") : null;
    setBusy(true);
    try {
      const payload = signInPayload({
        ...signIn,
        clientId,
        clientSecret: client.client_secret ?? "",
      });
      const created = await createIntegration(
        {
          // A scoped manager's integration starts Off, given to the manager.
          state: isGlobalHolder && !own ? access : undefined,
          name: name.trim(),
          description: entry.description,
          ...payload,
          // No client: Onyx's own client, or a client that the sign-in
          // registers.
          oauth_client: ownClient ? payload.oauth_client : null,
          config: {
            shape: "mcp_server",
            catalog_key: entry.key,
            products: entry.products.map((product) => ({
              key: product.key,
              enabled:
                !!enabled[product.key] && productAllowed(product, ownClient),
              url: urls[product.key]?.trim() || undefined,
            })),
          },
        },
        own
      );
      if (!own) toast.success(t("created", { name: created.name }));
      await refreshIntegrationLists();
      const detail = own
        ? integrationHref(created.id)
        : withConnectionTest(
            integrationDetailHref(
              created.id,
              created.setup_reason !== null ? "configuration" : "actions"
            )
          );
      if (signsIn) {
        const startOAuth = own ? startUserOAuth : startOrganizationOAuth;
        const signedIn = connectWithOAuth(
          (path) => startOAuth(created.id, path),
          detail,
          undefined,
          popup
        ).catch((error: unknown) => {
          if (!isSilentOAuthOutcome(error))
            toast.error(
              own
                ? oauthErrorMessage(error, connectionCopy("failed"))
                : organizationCopy("failed")
            );
          return null;
        });
        if (own)
          void signedIn.then((result) => {
            if (result === "connected")
              toast.success(
                connectionCopy("connected", { name: created.name })
              );
            return refreshIntegrationLists();
          });
        // The user's own sign-in goes on in its tab while this page goes to
        // the integration. Without a tab, it continues in this tab.
        const waits = !own || (!popup && !inSystemBrowser);
        if (waits && (await signedIn) === "redirected") return;
      }
      navigation.go(detail, { replace: true });
    } catch (error) {
      popup?.close();
      setError(
        error instanceof Error && error.message
          ? error.message
          : t("createFailed", { name: name.trim() || entry.name })
      );
      setBusy(false);
    }
  }

  const signInWith = oauthCopy("title", { source: entry.name });
  const cancelHref = own
    ? customizeTabHref("integrations")
    : browseIntegrationCatalogHref();
  const body = (
    <Section gap={4} alignItems="stretch" height="auto">
      {own ? (
        // The user's own integration has one sign-in, with nothing to fill.
        <Card padding={4}>
          <Content
            font="main-ui-action"
            icon={catalogLogo(entry)}
            enlargedIcon
            title={signInWith}
            description={t("ownSignIn", { name: entry.name })}
          />
        </Card>
      ) : (
        <>
          <Card padding={4}>
            <IntegrationNameField
              icon={catalogLogo(entry)}
              value={name}
              onChange={(value) => {
                setName(value);
                setError(null);
              }}
              showErrors={showErrors}
              disabled={busy}
            />
          </Card>
          <IntegrationSignInCard
            draft={signIn}
            onChange={setSignIn}
            methods={CATALOG_SIGN_IN_METHODS}
            shape="mcp_server"
            showErrors={showErrors}
            disabled={busy}
            requiresSignIn
            oauthClient={
              entry.needs_oauth_client ? (
                <CatalogClientFields
                  entry={entry}
                  ownClient={ownClient}
                  onOwnClientChange={setOwnClient}
                  values={client}
                  onChange={(values) => {
                    setClient(values);
                    setError(null);
                  }}
                  disabled={busy}
                  missingClientId={showErrors && missingClient}
                />
              ) : null
            }
          />
        </>
      )}
      {entry.products.length > 1 && (
        <Card padding={4}>
          <Section gap={3} alignItems="stretch" height="auto">
            <Content
              font="main-ui-action"
              title={t("products.title")}
              description={t("products.description")}
            />
            {entry.products.map((product) => (
              <InputHorizontal
                key={product.key}
                withLabel
                center
                title={product.name}
                description={
                  productAllowed(product, ownClient)
                    ? undefined
                    : (stateCopy.productReason(product.reason) ?? undefined)
                }
                disabled={busy || !productAllowed(product, ownClient)}
              >
                <InputCheckbox
                  aria-label={product.name}
                  checked={
                    !!enabled[product.key] && productAllowed(product, ownClient)
                  }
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
      {!own && (
        <>
          {isGlobalHolder && (
            <AudienceCard value={access} onChange={setAccess} disabled={busy} />
          )}
          <Card padding={4}>
            <Collapsible defaultOpen={false} title={addCopy("advanced")}>
              <Section gap={4} alignItems="stretch" height="auto">
                <Content
                  font="main-ui-action"
                  title={t("urls.title")}
                  description={t("urls.description")}
                />
                {entry.products.map((product) => (
                  <InputVertical key={product.key} title={product.name}>
                    <InputTypeIn
                      aria-label={t("urls.label", { name: product.name })}
                      placeholder={product.url}
                      value={urls[product.key] ?? product.url}
                      variant={busy ? "disabled" : "primary"}
                      onChange={(event) => {
                        setError(null);
                        setUrls((current) => ({
                          ...current,
                          [product.key]: event.target.value,
                        }));
                      }}
                    />
                  </InputVertical>
                ))}
              </Section>
            </Collapsible>
          </Card>
        </>
      )}
      {error && (
        <Section role="alert" height="auto" alignItems="start">
          <Text as="p" font="secondary-body" color="status-error-05">
            {error}
          </Text>
        </Section>
      )}
    </Section>
  );

  return (
    <form
      className="contents"
      onSubmit={(event) => {
        event.preventDefault();
        if (!busy) void submit();
      }}
    >
      <CreatePage
        trail={[listCrumb]}
        canLeave={() => !busy}
        parts={{
          title: own
            ? connectionCopy("connect.ariaLabel", { name: entry.name })
            : t("title", { name: entry.name }),
          description: own
            ? addCopy("personal", {
                share: isGlobalHolder || isScopedManager ? "yes" : "no",
              })
            : entry.description,
          body,
          footer: (
            <BasicModalFooter
              cancel={
                <Button
                  prominence="secondary"
                  disabled={busy}
                  onClick={() => navigation.go(cancelHref)}
                >
                  {addCopy("cancel")}
                </Button>
              }
              submit={
                <Button
                  type="submit"
                  disabled={busy}
                  icon={own && busy ? IconLoader : undefined}
                >
                  {own ? signInWith : busy ? t("submitting") : t("submit")}
                </Button>
              }
            />
          ),
        }}
      />
    </form>
  );
}
