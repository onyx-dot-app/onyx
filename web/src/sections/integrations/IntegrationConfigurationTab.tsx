"use client";

import { useState } from "react";
import isEqual from "lodash/isEqual";
import { useTranslations } from "next-intl";
import { Button, Card, InputSwitch, InputTypeIn, Text } from "@opal/components";
import {
  ConfirmationModalLayout,
  Content,
  InputHorizontal,
  InputVertical,
  Section,
  toast,
} from "@opal/layouts";
import { SvgAlertTriangle, SvgXCircle } from "@opal/icons";
import { useSWRConfig } from "swr";
import { connectWithOAuth } from "@/lib/integrations/connect";
import { oauthFailureMessage } from "@/lib/oauth/launch";
import { SWR_KEYS } from "@/lib/swr-keys";
import {
  deleteOrganizationConnection,
  saveOrganizationConnection,
  startOrganizationOAuth,
  updateIntegration,
} from "@/lib/integrations/svc";
import {
  FetchError,
  fetchErrorDetail,
  isCredentialRefusal,
} from "@/lib/fetcher";
import type {
  AdminIntegrationDetail,
  IntegrationAuthMethod,
  EndpointLineError,
  GraphQLConfig,
  IntegrationConfig,
  IntegrationUpdate,
  CatalogProductView,
} from "@/lib/integrations/types";
import {
  useIntegrationCatalog,
  useRefreshIntegration,
} from "@/lib/integrations/hooks";
import useUnsavedChangesGuard from "@/hooks/useUnsavedChangesGuard";
import UnsavedChangesModal from "@/sections/modals/UnsavedChangesModal";
import { integrationDetailHref } from "@/lib/integrations/utils";
import IntegrationAccessSection from "@/sections/integrations/IntegrationAccessSection";
import IntegrationSignInCard from "@/sections/integrations/IntegrationSignInFields";
import CatalogClientFields, {
  ownClientRequired,
  showsCatalogSetup,
  productAllowed,
} from "@/sections/integrations/CatalogClientFields";
import { useIntegrationStateCopy } from "@/sections/integrations/integrationLabels";
import CatalogProductPicker from "@/sections/integrations/CatalogProductPicker";
import CredentialFieldInputs from "@/sections/integrations/CredentialFieldInputs";
import IntegrationNameField from "@/sections/integrations/IntegrationNameField";
import GraphQLFields from "@/sections/integrations/GraphQLFields";
import { restBaseUrl } from "@/sections/integrations/detectApi";
import RestEndpointFields, {
  restDraftFrom,
  type RestDraft,
} from "@/sections/integrations/RestEndpointFields";
import {
  normalizedUrl,
  SIGN_IN_METHODS,
  signInDraftFromDetail,
  signInErrors,
  signInPayload,
  type SignInDraft,
  type SignInPayload,
} from "@/sections/integrations/signIn";

interface IntegrationConfigurationTabProps {
  integration: AdminIntegrationDetail;
  /** The card of the organization account, which a Test toast opens. */
  organizationCardRef?: React.Ref<HTMLDivElement>;
  /** The user's own private integration in Customize, through the member
   * routes: only its name, connection and the user's own sign-in. */
  own?: boolean;
}

export default function IntegrationConfigurationTab({
  integration,
  organizationCardRef,
  own = false,
}: IntegrationConfigurationTabProps) {
  const t = useTranslations("admin.integrations.detail.configuration");
  const signInCopy = useTranslations("admin.integrations.signIn");
  const productsCopy = useTranslations("admin.integrations.catalog.products");
  const stateCopy = useIntegrationStateCopy();
  const { mutate } = useSWRConfig();
  const refresh = useRefreshIntegration(integration.id);
  const readOnly = !own && !integration.can_manage;
  const [name, setName] = useState(integration.name);
  const [signIn, setSignIn] = useState<SignInDraft>(() =>
    signInDraftFromDetail(integration)
  );
  const [serverUrl, setServerUrl] = useState(
    integration.config.shape === "mcp_server"
      ? integration.config.server_url
      : ""
  );
  const savedRest =
    integration.config.shape === "openapi"
      ? restDraftFrom(integration.config)
      : { document: null, baseUrl: "", endpoints: "" };
  const [rest, setRest] = useState<RestDraft>(savedRest);
  const endpointsRequired = savedRest.endpoints.trim() !== "";
  const [lineErrors, setLineErrors] = useState<EndpointLineError[]>([]);
  const [graphql, setGraphql] = useState<GraphQLConfig | null>(
    integration.config.shape === "graphql" ? integration.config : null
  );
  const [alwaysAllow, setAlwaysAllow] = useState(
    integration.users_can_save_always_allow
  );
  const [fields, setFields] = useState<Record<string, string>>({});
  const [showErrors, setShowErrors] = useState(false);
  const [keyRefused, setKeyRefused] = useState(false);
  const [busy, setBusy] = useState(false);
  // A step that cuts off users waits in a dialog until the admin confirms.
  const [confirming, setConfirming] = useState<
    "disconnect" | "signIn" | "connection" | null
  >(null);
  // A schema import or introspection in flight; Save waits for it.
  const [loadingSchema, setLoadingSchema] = useState(false);
  // A refused or failed import; Save would keep the old spec, so it waits.
  const [importError, setImportError] = useState<string | null>(null);
  const catalogKey =
    integration.config.shape === "mcp_server"
      ? (integration.config.catalog_key ?? null)
      : null;
  const catalog = useIntegrationCatalog(catalogKey !== null);
  const entry = catalog.data?.find((candidate) => candidate.key === catalogKey);
  // The catalog sign-in edits Onyx's own client and a discovered or own
  // client. Another saved sign-in, such as a manual OAuth client on a server
  // that matches the catalog, keeps the regular sign-in fields.
  const savedClient = integration.oauth_client;
  const catalogSignIn =
    catalogKey !== null &&
    (integration.auth_method === null ||
      integration.auth_method === "oauth2") &&
    (savedClient === null ||
      savedClient.provider_mode === "onyx" ||
      savedClient.provider_mode === "discovery");
  // A catalog integration signs in with Onyx's own client (the onyx provider
  // mode), or with OAuth discovery: a client that the sign-in registers, or
  // the organization's own.
  const ownClient =
    (!!entry && ownClientRequired(entry)) || signIn.providerMode !== "onyx";
  const savedOwnClient =
    (!!entry && ownClientRequired(entry)) ||
    signInDraftFromDetail(integration).providerMode !== "onyx";
  // The saved products tell what the saved client serves; the catalog tells
  // what the default client serves.
  const allowed = (product: CatalogProductView) =>
    productAllowed(
      entry?.products.find((candidate) => candidate.key === product.key) ??
        product,
      ownClient
    );
  const savedSelection = new Set(
    (integration.config.shape === "mcp_server"
      ? integration.config.products
      : []
    )
      .filter((product) => product.enabled)
      .map((product) => product.key)
  );
  const [selectedProducts, setSelectedProducts] =
    useState<ReadonlySet<string>>(savedSelection);
  const [lastSavedSelection, setLastSavedSelection] = useState(savedSelection);
  if (!isEqual(savedSelection, lastSavedSelection)) {
    setLastSavedSelection(savedSelection);
    if (isEqual(selectedProducts, lastSavedSelection))
      setSelectedProducts(savedSelection);
  }
  // A product that the client cannot serve stays off, so only the others
  // count as a change.
  const selectionChanged = (
    integration.config.shape === "mcp_server" ? integration.config.products : []
  ).some(
    (product) =>
      allowed(product) &&
      selectedProducts.has(product.key) !== savedSelection.has(product.key)
  );
  const productOn = (product: CatalogProductView) =>
    selectedProducts.has(product.key) && allowed(product);
  const productPicker =
    catalogKey !== null && !!entry && entry.products.length > 1;
  const missingClientId =
    catalogSignIn &&
    !!entry?.needs_oauth_client &&
    ownClient &&
    !signIn.clientId.trim();
  const methods: readonly IntegrationAuthMethod[] = catalogSignIn
    ? ["oauth2"]
    : SIGN_IN_METHODS[integration.shape];
  const savedSignIn = signInPayload(signInDraftFromDetail(integration));
  // A sign-in change on a catalog integration that is saved on Onyx's own
  // client, which is no longer available, saves the organization's client.
  // Other saves keep the saved provider mode, also a manual client.
  const signInToSave: SignInDraft =
    ownClient &&
    signIn.providerMode === "onyx" &&
    !isEqual(signInPayload(signIn), savedSignIn)
      ? { ...signIn, providerMode: "discovery" }
      : signIn;
  const signInChanged = !isEqual(signInPayload(signInToSave), savedSignIn);
  // A new client secret or client authentication alone keeps the users'
  // connections: the server compares neither (sign_in_settings_for).
  const reconnectSettings = (payload: SignInPayload) =>
    payload.oauth_client
      ? {
          ...payload,
          oauth_client: {
            ...payload.oauth_client,
            client_secret: null,
            token_endpoint_auth_method: null,
          },
        }
      : payload;
  const signInReconnects = !isEqual(
    reconnectSettings(signInPayload(signInToSave)),
    reconnectSettings(savedSignIn)
  );
  // A new key remounts the sign-in card, so its send-as choice follows a
  // draft that replaces the old one.
  const [signInKey, setSignInKey] = useState(0);
  function replaceSignIn(next: SignInDraft) {
    setSignIn(next);
    setSignInKey((key) => key + 1);
  }
  // A sign-in that another admin saved replaces a draft with no change.
  const [lastSavedSignIn, setLastSavedSignIn] = useState(savedSignIn);
  if (!isEqual(savedSignIn, lastSavedSignIn)) {
    setLastSavedSignIn(savedSignIn);
    if (isEqual(signInPayload(signIn), lastSavedSignIn))
      replaceSignIn(signInDraftFromDetail(integration));
  }
  // A connection that another card or admin saved replaces each draft with
  // no change.
  const savedConnection = {
    serverUrl:
      integration.config.shape === "mcp_server"
        ? integration.config.server_url
        : "",
    rest: savedRest,
    graphql: integration.config.shape === "graphql" ? integration.config : null,
  };
  const [lastSavedConnection, setLastSavedConnection] =
    useState(savedConnection);
  if (!isEqual(savedConnection, lastSavedConnection)) {
    setLastSavedConnection(savedConnection);
    if (serverUrl === lastSavedConnection.serverUrl)
      setServerUrl(savedConnection.serverUrl);
    if (isEqual(rest, lastSavedConnection.rest)) setRest(savedConnection.rest);
    if (isEqual(graphql, lastSavedConnection.graphql))
      setGraphql(savedConnection.graphql);
  }
  // An organization value is for the server and sign-in that it was entered
  // for; it must not go to another one.
  const destination = [
    savedConnection.serverUrl,
    savedRest.baseUrl,
    savedConnection.graphql?.endpoint_url ?? "",
    integration.auth_mode,
    integration.auth_method,
  ];
  const [lastDestination, setLastDestination] = useState(destination);
  if (!isEqual(destination, lastDestination)) {
    setLastDestination(destination);
    setFields({});
    setKeyRefused(false);
  }
  const savedAlwaysAllow = integration.users_can_save_always_allow;
  const [lastSavedAlwaysAllow, setLastSavedAlwaysAllow] =
    useState(savedAlwaysAllow);
  if (savedAlwaysAllow !== lastSavedAlwaysAllow) {
    setLastSavedAlwaysAllow(savedAlwaysAllow);
    if (alwaysAllow === lastSavedAlwaysAllow) setAlwaysAllow(savedAlwaysAllow);
  }

  /** The config of the Connection card. */
  function nextConfig(): IntegrationConfig | null | undefined {
    const config = integration.config;
    if (config.shape === "mcp_server" && catalogKey !== null) {
      const changed = config.products.filter(
        (product) => productOn(product) !== product.enabled
      );
      if (changed.length === 0) return undefined;
      if (!config.products.some(productOn)) return null;
      return {
        shape: "mcp_server",
        catalog_key: catalogKey,
        // Without a transport, the server sets its default transport.
        transport: config.transport,
        products: changed.map((product) => ({
          key: product.key,
          enabled: productOn(product),
        })),
      };
    }
    if (config.shape === "mcp_server") {
      const url = normalizedUrl(serverUrl);
      if (!url) return null;
      return url === config.server_url
        ? undefined
        : {
            shape: "mcp_server",
            server_url: url,
            transport: config.transport,
          };
    }
    if (config.shape === "graphql") {
      if (!graphql) return undefined;
      if (!graphql.endpoint_url.trim() || !graphql.graphql_schema.trim())
        return null;
      const next = { ...graphql, endpoint_url: graphql.endpoint_url.trim() };
      return isEqual(next, config) ? undefined : next;
    }
    if (isEqual(rest, savedRest)) return undefined;
    const base = restBaseUrl(rest.baseUrl);
    // Blank lines would remove every action; a migrated app may have none.
    if (!base || (endpointsRequired && !rest.endpoints.trim())) return null;
    return {
      shape: "openapi",
      openapi_document: rest.document,
      base_url: base,
      endpoints: rest.endpoints.split("\n"),
    };
  }

  const nameChanged = name.trim() !== integration.name;
  const dirty =
    nameChanged ||
    (catalogKey === null
      ? nextConfig() !== undefined
      : ownClient !== savedOwnClient || selectionChanged) ||
    signInChanged ||
    (!own && alwaysAllow !== integration.users_can_save_always_allow);
  const unsavedChanges = useUnsavedChangesGuard({ isDirty: dirty });

  /** The server sets each connection to Needs reconnect when the address
   * that the credentials go to changes: the URL of a custom MCP server, the
   * base URL of a REST API or the GraphQL endpoint. */
  function destinationChanged(config: IntegrationConfig): boolean {
    const saved = integration.config;
    if (config.shape === "mcp_server")
      return (
        saved.shape === "mcp_server" &&
        config.server_url !== undefined &&
        config.server_url !== saved.server_url
      );
    if (config.shape === "graphql")
      return (
        saved.shape === "graphql" && config.endpoint_url !== saved.endpoint_url
      );
    return saved.shape === "openapi" && config.base_url !== saved.base_url;
  }

  /** Each card saves only its own part. A catalog app has no Connection
   * card. Its client decides which products can be on, so a sign-in save
   * sends the products too. */
  async function save(
    part: "name" | "connection" | "apps" | "signIn",
    confirmed = false
  ) {
    const config =
      part === "connection" ||
      part === "apps" ||
      (part === "signIn" && catalogKey !== null)
        ? nextConfig()
        : undefined;
    const signInPart = part === "signIn";
    if (
      (part === "name" && !name.trim()) ||
      config === null ||
      (signInPart && missingClientId) ||
      (signInPart && signInChanged && signInErrors(signInToSave).length > 0)
    ) {
      setShowErrors(true);
      return;
    }
    if (signInPart && signInReconnects && usersReconnect && !confirmed) {
      setConfirming("signIn");
      return;
    }
    if (
      part === "connection" &&
      config &&
      destinationChanged(config) &&
      connectionsReconnect !== null &&
      !confirmed
    ) {
      setConfirming("connection");
      return;
    }
    setConfirming(null);
    setBusy(true);
    setLineErrors([]);
    try {
      const update: IntegrationUpdate = {};
      // The sign-in fields replace the stored ones, so send them only on a
      // change.
      if (part === "signIn" && !own)
        update.users_can_save_always_allow = alwaysAllow;
      if (signInPart && signInChanged)
        Object.assign(update, signInPayload(signInToSave));
      if (config) update.config = config;
      if (part === "name") update.name = name.trim();
      if (Object.keys(update).length === 0) return setBusy(false);
      const saved = await updateIntegration(integration.id, update, own);
      // Only the saved card takes the saved values; the drafts of the other
      // cards stay.
      if (part === "name") setName(saved.name);
      if (config && saved.config.shape === "mcp_server")
        setSelectedProducts(
          new Set(
            saved.config.products
              .filter((product) => product.enabled)
              .map((product) => product.key)
          )
        );
      if (part === "connection") {
        if (saved.config.shape === "openapi")
          setRest(restDraftFrom(saved.config));
        if (saved.config.shape === "graphql") setGraphql(saved.config);
        if (saved.config.shape === "mcp_server")
          setServerUrl(saved.config.server_url);
      }
      if (signInPart) {
        replaceSignIn(signInDraftFromDetail(saved));
        // An unsaved organization value stays while its field stays.
        const kept = new Set(saved.credential_fields.map((field) => field.key));
        setFields((previous) =>
          Object.fromEntries(
            Object.entries(previous).filter(([key]) => kept.has(key))
          )
        );
      }
      // A new personal sign-in starts with no key or account, so the user
      // learns why the integration is not connected now.
      const method = saved.auth_method;
      toast.success(
        own &&
          signInPart &&
          signInChanged &&
          saved.auth_mode === "individual" &&
          (method === "api_key" || method === "oauth2")
          ? t("signIn.ownSavedConnect", { method })
          : t("saved", { part: part === "name" ? "name" : "other" })
      );
      if (config)
        await mutate(
          own
            ? SWR_KEYS.integrationActionPolicies(integration.id)
            : SWR_KEYS.adminIntegrationActions(integration.id)
        );
      await refresh();
    } catch (error) {
      if (error instanceof FetchError)
        setLineErrors(error.info?.line_errors ?? []);
      toast.error(fetchErrorDetail(error) ?? t("saveFailed"));
    } finally {
      setBusy(false);
    }
  }

  async function connectWithFields() {
    setBusy(true);
    setKeyRefused(false);
    try {
      await saveOrganizationConnection(integration.id, fields);
      setFields({});
      toast.success(t("organization.connected"));
      await refresh();
    } catch (error) {
      // A refused key shows under the key field, where the admin fixes it.
      if (isCredentialRefusal(error) && integration.auth_method === "api_key")
        setKeyRefused(true);
      else toast.error(fetchErrorDetail(error) ?? t("organization.failed"));
    } finally {
      setBusy(false);
    }
  }

  function connectOrganization() {
    setBusy(true);
    connectWithOAuth(
      (path) => startOrganizationOAuth(integration.id, path),
      integrationDetailHref(integration.id, "configuration")
    )
      .then(async (result) => {
        if (result !== "connected") return;
        toast.success(t("organization.connected"));
        await refresh();
      })
      .catch((error: unknown) => {
        const message = oauthFailureMessage(error, t("organization.failed"));
        if (message) toast.error(message);
      })
      .finally(() => setBusy(false));
  }

  async function disconnect() {
    setConfirming(null);
    setBusy(true);
    try {
      await deleteOrganizationConnection(integration.id);
      toast.success(t("organization.disconnected"));
      await refresh();
    } catch (error) {
      toast.error(fetchErrorDetail(error) ?? t("organization.failed"));
    } finally {
      setBusy(false);
    }
  }

  const organizationState = integration.organization_status?.state;
  const reconnect = organizationState === "needs_reconnect";
  // The users of a Required integration call with the organization account,
  // so the server keeps it connected.
  const required =
    integration.state === "required" ||
    integration.group_settings.some((setting) => setting.state === "required");
  // The organization connection is set up only in the Admin panel.
  const shared =
    !own &&
    integration.auth_mode === "shared" &&
    integration.auth_method !== null;
  // A sign-in change of a saved individual sign-in makes each user connect
  // again. On the user's own integration, it disconnects the user.
  const usersReconnect =
    integration.auth_mode === "individual" &&
    (integration.auth_method === "oauth2" ||
      integration.auth_method === "api_key");
  // Who must connect again after a new address: each user of an own
  // sign-in, or the admin for a working organization account. A client
  // credentials sign-in gets a new token by itself.
  const connectionsReconnect = usersReconnect
    ? "users"
    : shared &&
        (integration.auth_method === "oauth2" ||
          integration.auth_method === "api_key") &&
        organizationState === "connected"
      ? "organization"
      : null;
  const disabled = busy || readOnly;

  const saveButton = (part: Parameters<typeof save>[0], blocked = false) => (
    <Section flexDirection="row" justifyContent="end" height="auto">
      <Button
        disabled={disabled || blocked}
        aria-label={t("saveLabel", { card: part })}
        onClick={() => void save(part)}
      >
        {busy ? t("saving") : t("save")}
      </Button>
    </Section>
  );

  // No product would stay on: none is selected, or the client serves none.
  const productsError = catalogKey !== null &&
    showErrors &&
    nextConfig() === null && (
      <Text as="p" font="secondary-body" color="status-error-05">
        {entry?.products.some((product) => productAllowed(product, ownClient))
          ? productsCopy("required")
          : (stateCopy.productReason("needs_own_client") ?? "")}
      </Text>
    );

  return (
    <Section gap={4} alignItems="stretch" height="auto">
      {readOnly && (
        <Text font="secondary-body" color="text-03">
          {t("readOnly")}
        </Text>
      )}
      <Card padding={4}>
        <Section gap={4} alignItems="stretch" height="auto">
          <IntegrationNameField
            value={name}
            onChange={setName}
            showErrors={showErrors}
            disabled={disabled}
          />
          {saveButton("name", !nameChanged)}
        </Section>
      </Card>
      {productPicker && (
        <CatalogProductPicker
          entry={entry}
          ownClient={ownClient}
          selected={selectedProducts}
          onSelectedChange={setSelectedProducts}
          own={own}
          disabled={disabled}
          footer={
            <>
              {productsError}
              {saveButton(
                "apps",
                !selectionChanged || ownClient !== savedOwnClient
              )}
            </>
          }
        />
      )}
      {catalogKey === null && (
        <Card padding={4}>
          <Section gap={4} alignItems="stretch" height="auto">
            <Content font="main-ui-action" title={t("connection.title")} />
            {integration.config.shape === "mcp_server" ? (
              <InputVertical
                title={t("connection.serverUrl")}
                error={
                  showErrors && !normalizedUrl(serverUrl)
                    ? t("connection.serverUrlError")
                    : undefined
                }
              >
                <InputTypeIn
                  aria-label={t("connection.serverUrl")}
                  value={serverUrl}
                  variant={disabled ? "disabled" : "primary"}
                  onChange={(event) => setServerUrl(event.target.value)}
                />
              </InputVertical>
            ) : graphql ? (
              <GraphQLFields
                draft={graphql}
                onChange={setGraphql}
                showErrors={showErrors}
                disabled={disabled || loadingSchema}
                onLoadingChange={setLoadingSchema}
                importError={importError}
                onImportErrorChange={setImportError}
              />
            ) : (
              <RestEndpointFields
                draft={rest}
                onChange={(next) => {
                  setRest(next);
                  setLineErrors([]);
                }}
                lineErrors={lineErrors}
                showErrors={showErrors}
                endpointsRequired={endpointsRequired}
                disabled={disabled || loadingSchema}
                onImportingChange={setLoadingSchema}
                importError={importError}
                onImportErrorChange={setImportError}
              />
            )}
            {saveButton("connection", loadingSchema || importError !== null)}
          </Section>
        </Card>
      )}
      {/* The user's own catalog app signs in with Connect; its client is
          the organization's. */}
      {!(own && catalogSignIn) && (
        <IntegrationSignInCard
          key={signInKey}
          personal={own}
          saved
          draft={signIn}
          onChange={setSignIn}
          methods={methods}
          shape={integration.shape}
          showErrors={showErrors}
          disabled={disabled}
          requiresSignIn={catalogSignIn}
          oauthClient={
            !catalogSignIn ? undefined : entry && showsCatalogSetup(entry) ? (
              <CatalogClientFields
                entry={entry}
                ownClient={ownClient}
                onOwnClientChange={(checked) =>
                  setSignIn({
                    ...signIn,
                    providerMode: checked ? "discovery" : "onyx",
                    clientId: checked
                      ? (integration.oauth_client?.client_id ?? "")
                      : "",
                    clientSecret: "",
                  })
                }
                values={{
                  client_id: signIn.clientId,
                  client_secret: signIn.clientSecret,
                }}
                onChange={(values) =>
                  setSignIn({
                    ...signIn,
                    clientId: values.client_id ?? "",
                    clientSecret: values.client_secret ?? "",
                  })
                }
                disabled={disabled}
                missingClientId={showErrors && missingClientId}
                hasClientSecret={signIn.hasClientSecret}
                selectedProducts={selectedProducts}
              />
            ) : null
          }
          footer={
            <>
              {!productPicker && productsError}
              {integration.auth_mode !== "none" && (
                <Text as="p" font="secondary-body" color="text-03">
                  {signIn.authMethod === "client_credentials"
                    ? t("signIn.clientCredentialsDescription")
                    : own
                      ? t("signIn.ownDescription")
                      : t("signIn.description")}
                </Text>
              )}
              {!own && (
                <InputHorizontal
                  withLabel
                  title={t("alwaysAllow.title")}
                  description={t("alwaysAllow.description")}
                  disabled={disabled}
                >
                  <InputSwitch
                    aria-label={t("alwaysAllow.title")}
                    checked={alwaysAllow}
                    disabled={disabled}
                    onCheckedChange={setAlwaysAllow}
                  />
                </InputHorizontal>
              )}
              {saveButton("signIn")}
            </>
          }
        />
      )}
      {shared && (
        <Card
          ref={organizationCardRef}
          tabIndex={-1}
          aria-label={t("organization.title")}
          padding={4}
        >
          <Section gap={4} alignItems="stretch" height="auto">
            <Content
              font="main-ui-action"
              title={t("organization.title")}
              description={t("organization.description")}
            />
            <Section gap={0.25} alignItems="start" height="auto">
              <Text
                as="p"
                font="secondary-body"
                color={
                  reconnect
                    ? "status-warning-05"
                    : stateCopy.memberColor(
                        organizationState === "connected"
                          ? "connected"
                          : "not_connected"
                      )
                }
              >
                {reconnect
                  ? stateCopy.adminLabel("needs_reconnect")
                  : stateCopy.memberLabel(
                      organizationState === "connected"
                        ? "connected"
                        : "not_connected"
                    )}
              </Text>
              {stateCopy.adminReason(integration) && (
                <Text as="p" font="secondary-body" color="text-03">
                  {stateCopy.adminReason(integration) ?? ""}
                </Text>
              )}
            </Section>
            {organizationState !== "connected" &&
              integration.auth_method === "api_key" && (
                <CredentialFieldInputs
                  fields={integration.credential_fields}
                  values={fields}
                  onChange={(values) => {
                    setFields(values);
                    setKeyRefused(false);
                  }}
                  disabled={disabled}
                  error={(field) =>
                    keyRefused &&
                    field.key === integration.credential_fields[0]?.key
                      ? signInCopy("keyRefused")
                      : undefined
                  }
                />
              )}
            <Section
              flexDirection="row"
              justifyContent="end"
              gap={2}
              height="auto"
            >
              {integration.auth_method === "client_credentials" ? (
                // Onyx gets the token itself; this asks for a new one now.
                <Button
                  prominence={
                    organizationState === "connected" ? "secondary" : "primary"
                  }
                  disabled={disabled}
                  onClick={() => void connectWithFields()}
                >
                  {t("organization.newToken")}
                </Button>
              ) : organizationState !== "connected" ? null : required ? (
                <Text as="p" font="secondary-body" color="text-03">
                  {t("organization.requiredNoDisconnect")}
                </Text>
              ) : (
                <Button
                  prominence="secondary"
                  disabled={disabled}
                  onClick={() => setConfirming("disconnect")}
                >
                  {t("organization.disconnect")}
                </Button>
              )}
              {organizationState !== "connected" &&
                (integration.auth_method === "oauth2" ? (
                  <Button disabled={disabled} onClick={connectOrganization}>
                    {reconnect
                      ? t("organization.reconnect")
                      : t("organization.connect")}
                  </Button>
                ) : integration.auth_method === "api_key" ? (
                  <Button
                    disabled={
                      disabled ||
                      integration.credential_fields.some(
                        (field) => !fields[field.key]?.trim()
                      )
                    }
                    onClick={() => void connectWithFields()}
                  >
                    {reconnect
                      ? t("organization.reconnect")
                      : t("organization.connect")}
                  </Button>
                ) : null)}
            </Section>
          </Section>
        </Card>
      )}
      {!own && <IntegrationAccessSection integration={integration} />}
      {confirming === "disconnect" && (
        <ConfirmationModalLayout
          icon={SvgXCircle}
          color="error"
          title={t("organization.confirmDisconnect.title")}
          onClose={busy ? undefined : () => setConfirming(null)}
          submit={
            <Button
              variant="danger"
              disabled={busy}
              onClick={() => void disconnect()}
            >
              {t("organization.disconnect")}
            </Button>
          }
        >
          {t("organization.confirmDisconnect.description", {
            name: integration.name,
          })}
        </ConfirmationModalLayout>
      )}
      {confirming === "signIn" && (
        <ConfirmationModalLayout
          icon={SvgAlertTriangle}
          color="warning"
          title={t("signIn.confirm.title")}
          onClose={busy ? undefined : () => setConfirming(null)}
          submit={
            <Button disabled={busy} onClick={() => void save("signIn", true)}>
              {t("signIn.confirm.submit")}
            </Button>
          }
        >
          {!own
            ? t("signIn.confirm.description", { name: integration.name })
            : signInToSave.authMode === "none"
              ? t("signIn.confirm.ownNoSignIn", { name: integration.name })
              : t("signIn.confirm.ownDescription", { name: integration.name })}
        </ConfirmationModalLayout>
      )}
      {confirming === "connection" && (
        <ConfirmationModalLayout
          icon={SvgAlertTriangle}
          color="warning"
          title={t("connection.confirm.title")}
          onClose={busy ? undefined : () => setConfirming(null)}
          submit={
            <Button
              disabled={busy}
              onClick={() => void save("connection", true)}
            >
              {t("connection.confirm.submit")}
            </Button>
          }
        >
          {t("connection.confirm.description", {
            name: integration.name,
            who: connectionsReconnect ?? "users",
          })}
        </ConfirmationModalLayout>
      )}
      <UnsavedChangesModal
        open={unsavedChanges.confirmationOpen}
        onCancel={unsavedChanges.cancelLeave}
        onDiscard={unsavedChanges.discardAndLeave}
      />
    </Section>
  );
}
