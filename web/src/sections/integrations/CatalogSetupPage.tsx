"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { BasicModalFooter, Button, Card, Text } from "@opal/components";
import { SvgArrowLeft } from "@opal/icons";
import { Content, Section, toast } from "@opal/layouts";
import { IconLoader } from "@opal/loaders";
import { useNavigation } from "@opal/navigation";
import {
  browseIntegrationCatalogHref,
  customizeTabHref,
  integrationHref,
  setUpCatalogEntryHref,
} from "@/lib/customize/paths";
import { connectWithOAuth } from "@/lib/integrations/connect";
import {
  useIntegrationCatalog,
  useRefreshIntegrationLists,
  useSignInToOwnIntegration,
} from "@/lib/integrations/hooks";
import {
  createIntegration,
  startOrganizationOAuth,
} from "@/lib/integrations/svc";
import type {
  CatalogIntegrationView,
  IntegrationAuthMethod,
  IntegrationAvailability,
} from "@/lib/integrations/types";
import {
  oauthFailureMessage,
  opensOAuthInSystemBrowser,
} from "@/lib/oauth/launch";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { Permission } from "@/lib/types";
import {
  canSetUpCatalogEntry,
  integrationDetailHref,
  withConnectionTest,
} from "@/lib/integrations/utils";
import CustomizePanel, {
  CreatePage,
} from "@/sections/customize/CustomizePanel";
import { useListCrumb } from "@/sections/customize/useListCrumb";
import CatalogClientFields, {
  ownClientRequired,
  showsCatalogSetup,
  productAllowed,
} from "@/sections/integrations/CatalogClientFields";
import CatalogProductPicker, {
  chosenProducts,
} from "@/sections/integrations/CatalogProductPicker";
import { catalogLogo } from "@/sections/integrations/integrationLogo";
import { useIntegrationStateCopy } from "@/sections/integrations/integrationLabels";
import IntegrationAccessFields, {
  availabilityAfterAdd,
} from "@/sections/integrations/IntegrationAccessFields";
import IntegrationSection from "@/sections/integrations/IntegrationSection";
import IntegrationNameField from "@/sections/integrations/IntegrationNameField";
import IntegrationSignInCard from "@/sections/integrations/IntegrationSignInFields";
import {
  DEFAULT_SIGN_IN,
  signInPayload,
  type SignInDraft,
} from "@/sections/integrations/signIn";
import { fetchErrorDetail } from "@/lib/fetcher";

/** A catalog app signs in with OAuth, by each user or one account. */
const CATALOG_SIGN_IN_METHODS: readonly IntegrationAuthMethod[] = ["oauth2"];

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
  if (entry && canSetUpCatalogEntry(entry, from))
    return <CatalogSetupForm entry={entry} own={own} />;
  if (entry) return <CatalogSetupRefused entry={entry} own={own} />;
  return (
    <CustomizePanel
      trail={[listCrumb]}
      title={t("title", { name: catalogKey })}
      loading={isLoading}
      error={error ? t("loadFailed") : false}
      notFound={data && t("notFound")}
    />
  );
}

/** An entry that the user cannot set up here, in the layout of the setup
 * page: why, Back, and the Admin panel for a user who can set it up there. */
function CatalogSetupRefused({ entry, own }: CatalogSetupFormProps) {
  const t = useTranslations("admin.integrations.catalog");
  const navigation = useNavigation();
  const listCrumb = useListCrumb("integrations");
  // A manager sets the entry up for the organization in the Admin panel.
  const inAdmin = own && canSetUpCatalogEntry(entry, "admin");
  const reason = inAdmin
    ? t("refused.inAdmin", { name: entry.name })
    : own && ownClientRequired(entry)
      ? t("askAdmin", { name: entry.name })
      : t("cannotSetUp");
  return (
    <CreatePage
      trail={[listCrumb]}
      parts={{
        title: inAdmin
          ? t("refused.inAdminTitle", { name: entry.name })
          : t("refused.title", { name: entry.name }),
        body: (
          <Card padding={4}>
            <Content
              font="main-ui-action"
              icon={catalogLogo(entry)}
              enlargedIcon
              title={entry.name}
              description={reason}
            />
          </Card>
        ),
        footer: (
          <BasicModalFooter
            cancel={
              <Button
                prominence="secondary"
                icon={SvgArrowLeft}
                onClick={() =>
                  navigation.go(
                    own
                      ? customizeTabHref("integrations")
                      : browseIntegrationCatalogHref()
                  )
                }
              >
                {t("refused.back")}
              </Button>
            }
            submit={
              inAdmin ? (
                <Button
                  onClick={() =>
                    navigation.go(setUpCatalogEntryHref(entry.key, "admin"))
                  }
                >
                  {t("refused.openAdmin")}
                </Button>
              ) : undefined
            }
          />
        ),
      }}
    />
  );
}

interface CatalogSetupFormProps {
  entry: CatalogIntegrationView;
  /** The user's own private integration, through the member routes. */
  own: boolean;
}

/** The second screen of the add flow for one entry: the name, the apps of an
 * entry with more than one, the sign-in with its OAuth client and who can use
 * it. The user's own integration gets one sign-in line, and its button sets
 * it up and signs in. */
function CatalogSetupForm({ entry, own }: CatalogSetupFormProps) {
  const t = useTranslations("admin.integrations.catalog");
  const addCopy = useTranslations("admin.integrations.add");
  const accessCopy = useTranslations("admin.integrations.access");
  const organizationCopy = useTranslations(
    "admin.integrations.detail.configuration.organization"
  );
  const connectionCopy = useTranslations("plugins.member.connection");
  const oauthCopy = useTranslations("admin.credentials.oauth.signIn");
  const stateCopy = useIntegrationStateCopy();
  const navigation = useNavigation();
  const listCrumb = useListCrumb("integrations");
  const refreshIntegrationLists = useRefreshIntegrationLists();
  const signInToOwn = useSignInToOwnIntegration();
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
  // Every app starts selected; the client decides which ones it can serve.
  const [selectedProducts, setSelectedProducts] = useState<ReadonlySet<string>>(
    () => new Set(entry.products.map((product) => product.key))
  );
  const [access, setAccess] = useState<IntegrationAvailability>("available");
  const [showErrors, setShowErrors] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const clientId = client.client_id?.trim() ?? "";
  const missingClient = ownClient && !clientId;
  const onyxClient = entry.onyx_client_available && !ownClient;
  const chosen = chosenProducts(entry, selectedProducts, ownClient);
  const noProduct = chosen.size === 0;
  const noAllowedProduct = !entry.products.some((product) =>
    productAllowed(product, ownClient)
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
        providerMode: onyxClient ? "onyx" : "discovery",
        clientId,
        clientSecret: client.client_secret ?? "",
      });
      const created = await createIntegration(
        {
          // A scoped manager's integration starts Off, given to the manager.
          state:
            isGlobalHolder && !own
              ? availabilityAfterAdd(access, signIn)
              : undefined,
          name: name.trim(),
          description: entry.description,
          ...payload,
          // No client: the sign-in registers one.
          oauth_client: ownClient || onyxClient ? payload.oauth_client : null,
          config: {
            shape: "mcp_server",
            catalog_key: entry.key,
            transport: "STREAMABLE_HTTP",
            products: entry.products.map((product) => ({
              key: product.key,
              enabled: chosen.has(product.key),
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
      if (own) {
        if ((await signInToOwn(created, detail, popup)) === "redirected")
          return;
      } else if (signsIn) {
        const signedIn = await connectWithOAuth(
          (path) => startOrganizationOAuth(created.id, path),
          detail,
          undefined,
          popup
        ).catch((error: unknown) => {
          const message = oauthFailureMessage(
            error,
            organizationCopy("failed")
          );
          if (message) toast.error(message);
          return null;
        });
        if (signedIn === "redirected") return;
      }
      navigation.go(detail, { replace: true });
    } catch (error) {
      popup?.close();
      setError(
        fetchErrorDetail(error) ??
          t("createFailed", { name: name.trim() || entry.name })
      );
      setBusy(false);
    }
  }

  const signInWith = oauthCopy("title", { source: entry.name });
  const cancelHref = own
    ? customizeTabHref("integrations")
    : browseIntegrationCatalogHref();
  const productPicker = entry.products.length > 1 && (
    <CatalogProductPicker
      entry={entry}
      ownClient={ownClient}
      selected={selectedProducts}
      onSelectedChange={(next) => {
        setSelectedProducts(next);
        setError(null);
      }}
      own={own}
      disabled={busy}
    />
  );
  const body = (
    <Section gap={4} alignItems="stretch" height="auto">
      {own && productPicker}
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
          {productPicker}
          <IntegrationSignInCard
            draft={signIn}
            onChange={setSignIn}
            methods={CATALOG_SIGN_IN_METHODS}
            shape="mcp_server"
            showErrors={showErrors}
            disabled={busy}
            requiresSignIn
            oauthClient={
              showsCatalogSetup(entry) ? (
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
                  selectedProducts={selectedProducts}
                />
              ) : null
            }
          />
        </>
      )}
      {showErrors && noProduct && (
        <Text as="p" font="secondary-body" color="status-error-05">
          {noAllowedProduct
            ? (stateCopy.productReason("needs_own_client") ?? "")
            : t("products.required")}
        </Text>
      )}
      {!own && isGlobalHolder && (
        <IntegrationSection title={accessCopy("title")}>
          <IntegrationAccessFields
            name={name.trim()}
            policy={access}
            onPolicyChange={setAccess}
            createSignIn={signIn}
            disabled={busy}
          />
        </IntegrationSection>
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
