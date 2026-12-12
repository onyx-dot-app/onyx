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
  IntegrationCreate,
} from "@/lib/integrations/types";
import {
  isSilentOAuthOutcome,
  oauthFailureDetail,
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
 * from the entry, also when the organization has one already. Admin sets it
 * up for the organization. Customize sets it up as the user's own private
 * integration, for a manager too. */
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
  /** The user's own integration, private to them, through the member
   * routes. The server sets up only an entry that needs no OAuth app of the
   * organization this way. */
  own: boolean;
}

/** The second screen of the add flow for one entry: the name, the sign-in
 * with its OAuth client, the products, who can use it, and the server URLs
 * under More options. The user's own integration gets one sign-in card and
 * the products, and its button sets up the integration and signs in. */
function CatalogSetupForm({ entry, own }: CatalogSetupFormProps) {
  const t = useTranslations("admin.integrations.catalog");
  const addCopy = useTranslations("admin.integrations.add");
  const organizationCopy = useTranslations(
    "admin.integrations.detail.configuration.organization"
  );
  const connectionCopy = useTranslations("plugins.member.connection");
  const stateCopy = useIntegrationStateCopy();
  const navigation = useNavigation();
  const listCrumb = useListCrumb("integrations");
  const refreshIntegrationLists = useRefreshIntegrationLists();
  const { isGlobalHolder, isScopedManager } = usePermissionAuthority(
    Permission.MANAGE_ACTIONS
  );
  // A manager shares an integration in Admin after the setup.
  const canShare = isGlobalHolder || isScopedManager;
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

  function integrationBody(): Omit<IntegrationCreate, "name" | "state"> {
    const payload = signInPayload({
      ...signIn,
      clientId,
      clientSecret: client.client_secret ?? "",
    });
    return {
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
          enabled: !!enabled[product.key] && productAllowed(product, ownClient),
          url: urls[product.key]?.trim() || undefined,
        })),
      },
    };
  }

  function showCreateError(error: unknown, fallbackName: string) {
    setError(
      error instanceof Error && error.message
        ? error.message
        : t("createFailed", { name: fallbackName })
    );
    setBusy(false);
  }

  /** Sets up the user's own integration and starts their sign-in. The
   * sign-in continues in its tab after this page goes to the integration. */
  async function connectOwn() {
    setShowErrors(true);
    setError(null);
    if (noProduct) return;
    // The sign-in tab opens from the click, before the awaits.
    const inSystemBrowser = opensOAuthInSystemBrowser();
    const popup = inSystemBrowser ? null : window.open("about:blank", "_blank");
    setBusy(true);
    const created = await createIntegration(
      { name: entry.name, ...integrationBody() },
      true
    ).catch((error: unknown) => {
      popup?.close();
      showCreateError(error, entry.name);
      return null;
    });
    if (!created) return;
    await refreshIntegrationLists();
    const detail = integrationHref(created.id);
    const signedIn = connectWithOAuth(
      (path) => startUserOAuth(created.id, path),
      detail,
      undefined,
      popup
    ).then(
      (result) => {
        if (result === "connected")
          toast.success(connectionCopy("connected", { name: created.name }));
        void refreshIntegrationLists();
        return result;
      },
      (error: unknown) => {
        if (!isSilentOAuthOutcome(error))
          toast.error(
            oauthFailureDetail(error)?.description ??
              (error instanceof Error && error.message
                ? error.message
                : connectionCopy("failed"))
          );
        void refreshIntegrationLists();
        return null;
      }
    );
    // Without a tab, the sign-in continues in this tab and returns to the
    // integration.
    if (!popup && !inSystemBrowser && (await signedIn) === "redirected") return;
    navigation.go(detail, { replace: true });
  }

  async function submit() {
    setShowErrors(true);
    setError(null);
    if (!name.trim() || missingClient || noProduct) return;
    // The vendor's consent opens in a tab from the click, before the awaits.
    const consent = signIn.authMode === "shared";
    const popup =
      consent && !opensOAuthInSystemBrowser()
        ? window.open("about:blank", "_blank")
        : null;
    setBusy(true);
    try {
      const created = await createIntegration({
        // A scoped manager's integration starts Off, given to the manager.
        state: isGlobalHolder ? access : undefined,
        name: name.trim(),
        ...integrationBody(),
      });
      toast.success(t("created", { name: created.name }));
      await refreshIntegrationLists();
      const detail = withConnectionTest(
        integrationDetailHref(
          created.id,
          created.setup_reason !== null ? "configuration" : "actions"
        )
      );
      if (consent) {
        try {
          if (
            (await connectWithOAuth(
              (path) => startOrganizationOAuth(created.id, path),
              detail,
              undefined,
              popup
            )) === "redirected"
          )
            return;
        } catch (error) {
          if (!isSilentOAuthOutcome(error))
            toast.error(organizationCopy("failed"));
        }
      }
      navigation.go(detail, { replace: true });
    } catch (error) {
      popup?.close();
      showCreateError(error, name.trim() || entry.name);
    }
  }

  const nameField = (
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
  );

  const body = (
    <Section gap={4} alignItems="stretch" height="auto">
      {own ? (
        // The user's own integration has one sign-in, with nothing to fill.
        <Card padding={4}>
          <Content
            font="main-ui-action"
            icon={catalogLogo(entry)}
            enlargedIcon
            title={t("signInWith", { name: entry.name })}
            description={t("ownSignIn", { name: entry.name })}
          />
        </Card>
      ) : (
        <>
          <Card padding={4}>{nameField}</Card>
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
      {isGlobalHolder && !own && (
        <AudienceCard value={access} onChange={setAccess} disabled={busy} />
      )}
      {!own && (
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
        if (!busy) void (own ? connectOwn() : submit());
      }}
    >
      <CreatePage
        trail={[listCrumb]}
        canLeave={() => !busy}
        parts={{
          title: own
            ? t("connectTitle", { name: entry.name })
            : t("title", { name: entry.name }),
          description: own
            ? t("ownDescription", { share: canShare ? "yes" : "no" })
            : entry.description,
          body,
          footer: (
            <BasicModalFooter
              cancel={
                <Button
                  prominence="secondary"
                  disabled={busy}
                  onClick={() =>
                    navigation.go(
                      own
                        ? customizeTabHref("integrations")
                        : browseIntegrationCatalogHref()
                    )
                  }
                >
                  {addCopy("cancel")}
                </Button>
              }
              submit={
                own ? (
                  <Button
                    type="submit"
                    disabled={busy}
                    icon={busy ? IconLoader : undefined}
                  >
                    {t("signInWith", { name: entry.name })}
                  </Button>
                ) : (
                  <Button type="submit" disabled={busy}>
                    {busy ? t("submitting") : t("submit")}
                  </Button>
                )
              }
            />
          ),
        }}
      />
    </form>
  );
}
