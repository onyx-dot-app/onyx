"use client";

import { useState } from "react";
import isEqual from "lodash/isEqual";
import { useTranslations } from "next-intl";
import {
  Button,
  Card,
  Collapsible,
  InputCheckbox,
  InputSwitch,
  InputTypeIn,
  MessageCard,
  Text,
} from "@opal/components";
import {
  Content,
  InputHorizontal,
  InputVertical,
  Section,
  toast,
} from "@opal/layouts";
import { useSWRConfig } from "swr";
import { connectWithOAuth } from "@/lib/integrations/connect";
import { isSilentOAuthOutcome } from "@/lib/oauth/launch";
import { SWR_KEYS } from "@/lib/swr-keys";
import {
  deleteOrganizationConnection,
  saveOrganizationConnection,
  startOrganizationOAuth,
  updateIntegration,
} from "@/lib/integrations/svc";
import { FetchError } from "@/lib/fetcher";
import type {
  AdminIntegrationDetail,
  AuthMethod,
  EndpointLineError,
  GraphQLConfig,
  IntegrationConfig,
  IntegrationUpdate,
  CatalogProductView,
} from "@/lib/integrations/types";
import {
  useIntegrationCatalog,
  useRefreshIntegrationLists,
} from "@/lib/integrations/hooks";
import useUnsavedChangesGuard from "@/hooks/useUnsavedChangesGuard";
import UnsavedChangesModal from "@/sections/modals/UnsavedChangesModal";
import { integrationDetailHref } from "@/lib/integrations/utils";
import IntegrationSignInCard from "@/sections/integrations/IntegrationSignInFields";
import CatalogClientFields, {
  ownClientRequired,
  productAllowed,
} from "@/sections/integrations/CatalogClientFields";
import { useIntegrationStateCopy } from "@/sections/integrations/integrationLabels";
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
} from "@/sections/integrations/signIn";

interface IntegrationConfigurationTabProps {
  integration: AdminIntegrationDetail;
  onChanged: () => Promise<AdminIntegrationDetail | undefined>;
}

export default function IntegrationConfigurationTab({
  integration,
  onChanged,
}: IntegrationConfigurationTabProps) {
  const t = useTranslations("admin.integrations.detail.configuration");
  const productsCopy = useTranslations("admin.integrations.catalog.products");
  const urlsCopy = useTranslations("admin.integrations.catalog.urls");
  const stateCopy = useIntegrationStateCopy();
  const { mutate } = useSWRConfig();
  const refreshIntegrationLists = useRefreshIntegrationLists();
  const readOnly = !integration.can_manage;
  const [name, setName] = useState(integration.name);
  const [signIn, setSignIn] = useState<SignInDraft>(() =>
    signInDraftFromDetail(integration)
  );
  const [serverUrl, setServerUrl] = useState(
    integration.config.shape === "mcp_server"
      ? integration.config.server_url
      : ""
  );
  // The products of a catalog integration that the admin turned on or off,
  // and the server URLs that the admin changed.
  const [products, setProducts] = useState<Record<string, boolean>>({});
  const [urls, setUrls] = useState<Record<string, string>>({});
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
  const [busy, setBusy] = useState(false);
  // A schema import or introspection in flight; Save waits for it.
  const [loadingSchema, setLoadingSchema] = useState(false);
  // A refused or failed import; Save would keep the old spec, so it waits.
  const [importError, setImportError] = useState<string | null>(null);
  const catalogKey =
    integration.config.shape === "mcp_server"
      ? integration.config.catalog_key
      : null;
  const catalog = useIntegrationCatalog(catalogKey !== null);
  const entry = catalog.data?.find((candidate) => candidate.key === catalogKey);
  // A catalog integration signs in with OAuth discovery: with Onyx's own
  // client, a client that the sign-in registers, or the organization's own.
  const [ownClientDraft, setOwnClientDraft] = useState(
    () => !!integration.oauth_client?.client_id
  );
  const clientRequired = !!entry && ownClientRequired(entry);
  const ownClient = clientRequired || ownClientDraft;
  const savedOwnClient =
    clientRequired || !!integration.oauth_client?.client_id;
  // The saved products tell what the saved client serves; the catalog tells
  // what the default client serves.
  const allowed = (product: CatalogProductView) =>
    productAllowed(
      entry?.products.find((candidate) => candidate.key === product.key) ??
        product,
      ownClient
    );
  const productOn = (product: CatalogProductView) =>
    (products[product.key] ?? product.enabled) && allowed(product);
  const missingClientId =
    !!entry?.needs_oauth_client && ownClient && !signIn.clientId.trim();
  const methods: readonly AuthMethod[] =
    catalogKey !== null ? ["oauth2"] : SIGN_IN_METHODS[integration.shape];
  const savedSignIn = signInPayload(signInDraftFromDetail(integration));
  const signInChanged = !isEqual(signInPayload(signIn), savedSignIn);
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

  /** The config of the Connection card. `withUrls: false` leaves out the
   * server URL drafts, as the sign-in save sends only the products. */
  function nextConfig(withUrls = true): IntegrationConfig | null | undefined {
    const config = integration.config;
    if (config.shape === "mcp_server" && config.catalog_key !== null) {
      const url = (product: CatalogProductView) =>
        (withUrls ? urls[product.key]?.trim() : undefined) ?? product.url;
      const changed = config.products.filter(
        (product) =>
          productOn(product) !== product.enabled || url(product) !== product.url
      );
      if (changed.length === 0) return undefined;
      if (
        !config.products.some(productOn) ||
        changed.some((product) => !normalizedUrl(url(product)))
      )
        return null;
      return {
        shape: "mcp_server",
        catalog_key: config.catalog_key,
        products: changed.map((product) => ({
          key: product.key,
          enabled: productOn(product),
          url: url(product),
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
    nextConfig() !== undefined ||
    signInChanged ||
    alwaysAllow !== integration.users_can_save_always_allow;
  const unsavedChanges = useUnsavedChangesGuard({ isDirty: dirty });

  async function refresh() {
    await Promise.all([refreshIntegrationLists(), onChanged()]);
  }

  /** Each card saves only its own part. A catalog app's client decides
   * which products can be on, so a sign-in save sends the products too, and
   * a products save sends a changed client choice too. */
  async function save(part: "name" | "connection" | "signIn") {
    const config =
      part === "connection"
        ? nextConfig()
        : part === "signIn" && catalogKey !== null
          ? nextConfig(false)
          : undefined;
    const signInPart =
      part === "signIn" ||
      (part === "connection" &&
        catalogKey !== null &&
        ownClient !== savedOwnClient);
    if (
      (part === "name" && !name.trim()) ||
      config === null ||
      (signInPart && missingClientId) ||
      (signInPart && signInChanged && signInErrors(signIn).length > 0)
    ) {
      setShowErrors(true);
      return;
    }
    setBusy(true);
    setLineErrors([]);
    try {
      const update: IntegrationUpdate = {};
      // The sign-in fields replace the stored ones, so send them only on a
      // change.
      if (part === "signIn") update.users_can_save_always_allow = alwaysAllow;
      if (signInPart && signInChanged)
        Object.assign(update, signInPayload(signIn));
      if (config) update.config = config;
      if (part === "name") update.name = name.trim();
      if (Object.keys(update).length === 0) return setBusy(false);
      const saved = await updateIntegration(integration.id, update);
      // Only the saved card takes the saved values; the drafts of the other
      // cards stay.
      if (part === "name") setName(saved.name);
      if (part === "connection") {
        if (saved.config.shape === "openapi")
          setRest(restDraftFrom(saved.config));
        if (saved.config.shape === "graphql") setGraphql(saved.config);
        if (saved.config.shape === "mcp_server")
          setServerUrl(saved.config.server_url);
        setUrls({});
      }
      if (config) setProducts({});
      if (signInPart) {
        replaceSignIn(signInDraftFromDetail(saved));
        setOwnClientDraft(!!saved.oauth_client?.client_id);
        // An unsaved organization value stays while its field stays.
        const kept = new Set(saved.credential_fields.map((field) => field.key));
        setFields((previous) =>
          Object.fromEntries(
            Object.entries(previous).filter(([key]) => kept.has(key))
          )
        );
      }
      toast.success(t("saved"));
      if (config)
        await mutate(SWR_KEYS.adminIntegrationActions(integration.id));
      await refresh();
    } catch (error) {
      if (error instanceof FetchError)
        setLineErrors(error.info?.line_errors ?? []);
      toast.error(error instanceof Error ? error.message : t("saveFailed"));
    } finally {
      setBusy(false);
    }
  }

  async function connectWithFields() {
    setBusy(true);
    try {
      await saveOrganizationConnection(integration.id, fields);
      setFields({});
      toast.success(t("organization.connected"));
      await refresh();
    } catch (error) {
      toast.error(
        error instanceof Error ? error.message : t("organization.failed")
      );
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
        if (!isSilentOAuthOutcome(error)) toast.error(t("organization.failed"));
      })
      .finally(() => setBusy(false));
  }

  async function disconnect() {
    setBusy(true);
    try {
      await deleteOrganizationConnection(integration.id);
      toast.success(t("organization.disconnected"));
      await refresh();
    } catch (error) {
      toast.error(
        error instanceof Error ? error.message : t("organization.failed")
      );
    } finally {
      setBusy(false);
    }
  }

  const organizationState = integration.organization_status?.state;
  // The users of a Required integration call with the organization account,
  // so the server keeps it connected.
  const required =
    integration.state === "required" ||
    integration.group_settings.some((setting) => setting.state === "required");
  const shared =
    integration.auth_mode === "shared" && integration.auth_method !== null;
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
          {saveButton("name")}
        </Section>
      </Card>
      <Card padding={4}>
        <Section gap={4} alignItems="stretch" height="auto">
          <Content
            font="main-ui-action"
            title={
              integration.config.shape === "mcp_server" &&
              integration.config.catalog_key !== null
                ? productsCopy("title")
                : t("connection.title")
            }
            description={
              integration.config.shape === "mcp_server" &&
              integration.config.catalog_key !== null
                ? productsCopy("description")
                : undefined
            }
          />
          {integration.config.shape === "mcp_server" &&
          integration.config.catalog_key !== null ? (
            <>
              {integration.config.products.map((product) => (
                <InputHorizontal
                  key={product.key}
                  withLabel
                  center
                  title={product.name}
                  description={
                    stateCopy.productReason(
                      !allowed(product)
                        ? "needs_own_client"
                        : product.reason === "needs_own_client"
                          ? null
                          : product.reason
                    ) ?? undefined
                  }
                  disabled={disabled || !allowed(product)}
                >
                  <InputCheckbox
                    aria-label={product.name}
                    checked={productOn(product)}
                    onCheckedChange={(checked) =>
                      setProducts((current) => ({
                        ...current,
                        [product.key]: checked,
                      }))
                    }
                  />
                </InputHorizontal>
              ))}
              {showErrors && nextConfig() === null && (
                <Text as="p" font="secondary-body" color="status-error-05">
                  {productsCopy("required")}
                </Text>
              )}
            </>
          ) : integration.config.shape === "mcp_server" ? (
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
          {integration.config.shape === "mcp_server" &&
            integration.config.catalog_key !== null && (
              <Collapsible
                defaultOpen={false}
                title={urlsCopy("title")}
                description={urlsCopy("description")}
              >
                <Section gap={2} alignItems="stretch" height="auto">
                  {integration.config.products.map((product) => (
                    <InputTypeIn
                      key={product.key}
                      aria-label={urlsCopy("label", { name: product.name })}
                      value={urls[product.key] ?? product.url}
                      variant={disabled ? "disabled" : "primary"}
                      onChange={(event) =>
                        setUrls({ ...urls, [product.key]: event.target.value })
                      }
                    />
                  ))}
                </Section>
              </Collapsible>
            )}
          {saveButton("connection", loadingSchema || importError !== null)}
        </Section>
      </Card>
      <IntegrationSignInCard
        key={signInKey}
        draft={signIn}
        onChange={setSignIn}
        methods={methods}
        shape={integration.shape}
        showErrors={showErrors}
        disabled={disabled}
        requiresSignIn={catalogKey !== null}
        oauthClient={
          catalogKey === null ? undefined : entry?.needs_oauth_client ? (
            <CatalogClientFields
              entry={entry}
              ownClient={ownClient}
              onOwnClientChange={(checked) => {
                setOwnClientDraft(checked);
                // Off: Onyx's own client signs in.
                setSignIn({
                  ...signIn,
                  clientId: checked
                    ? (integration.oauth_client?.client_id ?? "")
                    : "",
                  clientSecret: "",
                });
              }}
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
            />
          ) : null
        }
        footer={
          <>
            {integration.auth_mode !== "none" && (
              <Text as="p" font="secondary-body" color="text-03">
                {signIn.authMethod === "client_credentials"
                  ? t("signIn.clientCredentialsDescription")
                  : t("signIn.description")}
              </Text>
            )}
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
            {saveButton("signIn")}
          </>
        }
      />
      {shared && (
        <Card padding={4}>
          <Section gap={4} alignItems="stretch" height="auto">
            <Content
              font="main-ui-action"
              title={t("organization.title")}
              description={t("organization.description")}
            />
            {integration.organization_status?.reason && (
              <MessageCard
                variant="warning"
                title={integration.organization_status.reason}
              />
            )}
            <Section gap={0.25} alignItems="start" height="auto">
              <Text
                as="p"
                font="secondary-body"
                color={stateCopy.memberColor(
                  organizationState === "connected"
                    ? "connected"
                    : "not_connected"
                )}
              >
                {stateCopy.memberLabel(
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
                  onChange={setFields}
                  disabled={disabled}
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
              ) : organizationState !== "connected" &&
                organizationState !== "needs_reconnect" ? null : required ? (
                <Text as="p" font="secondary-body" color="text-03">
                  {t("organization.requiredNoDisconnect")}
                </Text>
              ) : (
                <Button
                  prominence="secondary"
                  disabled={disabled}
                  onClick={() => void disconnect()}
                >
                  {t("organization.disconnect")}
                </Button>
              )}
              {organizationState !== "connected" &&
                (integration.auth_method === "oauth2" ? (
                  <Button disabled={disabled} onClick={connectOrganization}>
                    {t("organization.connect")}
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
                    {t("organization.connect")}
                  </Button>
                ) : null)}
            </Section>
          </Section>
        </Card>
      )}
      <UnsavedChangesModal
        open={unsavedChanges.confirmationOpen}
        onCancel={unsavedChanges.cancelLeave}
        onDiscard={unsavedChanges.discardAndLeave}
      />
    </Section>
  );
}
