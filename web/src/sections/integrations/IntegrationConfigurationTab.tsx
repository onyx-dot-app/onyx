"use client";

import { useState } from "react";
import isEqual from "lodash/isEqual";
import { useTranslations } from "next-intl";
import {
  Button,
  Card,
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
  IntegrationAuthMethod,
  EndpointLineError,
  GraphQLConfig,
  IntegrationConfig,
  IntegrationUpdate,
  CatalogProductView,
} from "@/lib/integrations/types";
import {
  useIntegrationCatalog,
  useIntegrationPresets,
  useRefreshIntegration,
} from "@/lib/integrations/hooks";
import useUnsavedChangesGuard from "@/hooks/useUnsavedChangesGuard";
import UnsavedChangesModal from "@/sections/modals/UnsavedChangesModal";
import { integrationDetailHref } from "@/lib/integrations/utils";
import IntegrationSignInFields, {
  SignInModeField,
} from "@/sections/integrations/IntegrationSignInFields";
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
  presetAuthMethods,
  SIGN_IN_METHODS,
  signInDraftFromDetail,
  signInErrors,
  signInPayload,
  type SignInDraft,
} from "@/sections/integrations/signIn";

interface IntegrationConfigurationTabProps {
  integration: AdminIntegrationDetail;
}

export default function IntegrationConfigurationTab({
  integration,
}: IntegrationConfigurationTabProps) {
  const t = useTranslations("admin.integrations.detail.configuration");
  const productsCopy = useTranslations("admin.integrations.catalog.products");
  const stateCopy = useIntegrationStateCopy();
  const { mutate } = useSWRConfig();
  const refresh = useRefreshIntegration(integration.id);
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
  // The products of a catalog integration that the admin turned on or off.
  const [products, setProducts] = useState<Record<string, boolean>>({});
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
  const [presetCredentials, setPresetCredentials] = useState<
    Record<string, string>
  >({});
  const [showErrors, setShowErrors] = useState(false);
  const [busy, setBusy] = useState(false);
  // A schema import or introspection in flight; Save waits for it.
  const [loadingSchema, setLoadingSchema] = useState(false);
  // A refused or failed import; Save would keep the old spec, so it waits.
  const [importError, setImportError] = useState<string | null>(null);
  const presets = useIntegrationPresets(integration.shape === "preset");
  const preset = presets.data?.find(
    (option) => option.id === integration.preset_id
  );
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
    catalogSignIn &&
    !!entry?.needs_oauth_client &&
    ownClient &&
    !signIn.clientId.trim();
  const methods: readonly IntegrationAuthMethod[] = catalogSignIn
    ? ["oauth2"]
    : integration.shape === "preset"
      ? preset
        ? presetAuthMethods(preset)
        : integration.auth_method
          ? [integration.auth_method]
          : []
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
          enabled: !product.enabled,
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
    if (config.shape === "custom") return undefined;
    if (config.shape === "graphql") {
      if (!graphql) return undefined;
      if (!graphql.endpoint_url.trim() || !graphql.graphql_schema.trim())
        return null;
      const next = { ...graphql, endpoint_url: graphql.endpoint_url.trim() };
      return isEqual(next, config) ? undefined : next;
    }
    if (config.shape === "openapi") {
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
    const filled = Object.fromEntries(
      Object.entries(presetCredentials).flatMap(([key, value]) =>
        value.trim() ? [[key, value.trim()]] : []
      )
    );
    if (!preset || Object.keys(filled).length === 0) return undefined;
    if (
      preset.required_org_credential_fields.some((field) => !filled[field.key])
    )
      return null;
    return {
      shape: "preset",
      preset_id: config.preset_id,
      organization_credentials: filled,
    };
  }

  const nameChanged = name.trim() !== integration.name;
  const dirty =
    nameChanged ||
    nextConfig() !== undefined ||
    signInChanged ||
    alwaysAllow !== integration.users_can_save_always_allow;
  const unsavedChanges = useUnsavedChangesGuard({ isDirty: dirty });

  async function save() {
    const config = nextConfig();
    if (
      !name.trim() ||
      config === null ||
      missingClientId ||
      (signInChanged && signInErrors(signInToSave).length > 0)
    ) {
      setShowErrors(true);
      return;
    }
    setBusy(true);
    setLineErrors([]);
    try {
      const update: IntegrationUpdate = {
        users_can_save_always_allow: alwaysAllow,
      };
      // The sign-in fields replace the stored ones, so send them only on a
      // change.
      if (signInChanged) Object.assign(update, signInPayload(signInToSave));
      if (config) update.config = config;
      if (nameChanged) update.name = name.trim();
      const saved = await updateIntegration(integration.id, update);
      setName(saved.name);
      setSignIn(signInDraftFromDetail(saved));
      if (saved.config.shape === "openapi")
        setRest(restDraftFrom(saved.config));
      if (saved.config.shape === "graphql") setGraphql(saved.config);
      setPresetCredentials({});
      setProducts({});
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

  return (
    <Section gap={4} alignItems="stretch" height="auto">
      {readOnly && (
        <Text font="secondary-body" color="text-03">
          {t("readOnly")}
        </Text>
      )}
      <Card padding={4}>
        <IntegrationNameField
          value={name}
          onChange={setName}
          showErrors={showErrors}
          disabled={disabled}
        />
      </Card>
      {integration.config.shape === "preset" &&
        preset &&
        preset.required_org_credential_fields.length > 0 && (
          <Card padding={4}>
            <Section gap={4} alignItems="stretch" height="auto">
              <Content
                font="main-ui-action"
                title={t("preset.title")}
                description={t("preset.description")}
              />
              <CredentialFieldInputs
                fields={preset.required_org_credential_fields}
                values={presetCredentials}
                onChange={setPresetCredentials}
                disabled={disabled}
                error={(field) =>
                  showErrors &&
                  nextConfig() === null &&
                  !presetCredentials[field.key]?.trim()
                    ? t("preset.credentialRequired")
                    : undefined
                }
              />
            </Section>
          </Card>
        )}
      {integration.config.shape !== "preset" &&
        integration.config.shape !== "custom" && (
          <Card padding={4}>
            <Section gap={4} alignItems="stretch" height="auto">
              <Content
                font="main-ui-action"
                title={
                  catalogKey !== null
                    ? productsCopy("title")
                    : t("connection.title")
                }
                description={
                  catalogKey !== null ? productsCopy("description") : undefined
                }
              />
              {integration.config.shape === "mcp_server" &&
              catalogKey !== null ? (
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
                              : (product.reason ?? null)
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
            </Section>
          </Card>
        )}
      <Card padding={4}>
        <Section gap={4} alignItems="stretch" height="auto">
          <Content
            font="main-ui-action"
            title={t("signIn.title")}
            description={
              integration.auth_mode === "none"
                ? undefined
                : signIn.authMethod === "client_credentials"
                  ? t("signIn.clientCredentialsDescription")
                  : t("signIn.description")
            }
          />
          {catalogSignIn ? (
            <SignInModeField
              draft={signIn}
              onChange={setSignIn}
              methods={methods}
              shape={integration.shape}
              showErrors={showErrors}
              disabled={disabled}
              requiresSignIn
            />
          ) : (
            <IntegrationSignInFields
              draft={signIn}
              onChange={setSignIn}
              methods={methods}
              shape={integration.shape}
              showErrors={showErrors}
              disabled={disabled}
            />
          )}
          {catalogSignIn && entry && (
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
            />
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
          <Section flexDirection="row" justifyContent="end" height="auto">
            <Button
              disabled={disabled || loadingSchema || importError !== null}
              onClick={() => void save()}
            >
              {busy ? t("saving") : t("save")}
            </Button>
          </Section>
        </Section>
      </Card>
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
