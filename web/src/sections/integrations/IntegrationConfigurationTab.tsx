"use client";

import { useEffect, useState } from "react";
import isEqual from "lodash/isEqual";
import { useTranslations } from "next-intl";
import { Button, Text } from "@opal/components";
import { ConfirmationModalLayout, Section, toast } from "@opal/layouts";
import { SvgAlertTriangle } from "@opal/icons";
import { fetchErrorDetail, isCredentialRefusal } from "@/lib/fetcher";
import type {
  AdminIntegrationDetail,
  IntegrationConfig,
  IntegrationUpdate,
  CatalogProductView,
  McpTransport,
} from "@/lib/integrations/types";
import {
  useIntegrationCatalog,
  useSaveIntegration,
} from "@/lib/integrations/hooks";
import useUnsavedChangesGuard from "@/hooks/useUnsavedChangesGuard";
import UnsavedChangesModal from "@/sections/modals/UnsavedChangesModal";
import {
  productAllowed,
  type IntegrationConfigurationSection,
} from "@/lib/integrations/utils";
import IntegrationAccessSection from "@/sections/integrations/IntegrationAccessSection";
import DetailSection, {
  type DetailSectionSave,
} from "@/sections/customize/DetailSection";
import IntegrationSignInSection from "@/sections/integrations/IntegrationSignInSection";
import IntegrationAdvancedSection, {
  remoteTransport,
} from "@/sections/integrations/IntegrationAdvancedSection";
import { useIntegrationStateCopy } from "@/sections/integrations/integrationLabels";
import CatalogProductPicker from "@/sections/integrations/CatalogProductPicker";
import {
  intentOf,
  keyFieldNames,
  probeServer,
  reconnectsAfterChange,
  signInDraftFromDetail,
  signInErrors,
  signInPayload,
  type McpProbe,
  type SignInDraft,
  type SignInPayload,
} from "@/sections/integrations/signIn";

/** The sign-in fields that the Advanced section edits and saves. */
type AdvancedSignIn = Pick<SignInDraft, "scopes" | "tokenEndpointAuthMethod">;

/** The sections that Configuration shows. The user's own private
 * integration has no Access, and its catalog app signs in with Connect on
 * the organization's client, so it has no Sign-in either. */
export function configurationSections(
  integration: AdminIntegrationDetail,
  own: boolean
): Record<IntegrationConfigurationSection, boolean> {
  const { config } = integration;
  const catalog = config.shape === "mcp_server" && !!config.catalog_key;
  return {
    apps: catalog && config.products.length > 1,
    signIn: !(own && catalog && catalogSignIn(integration)),
    access: !own,
    advanced: config.shape === "mcp_server" && !catalog,
  };
}

/** The catalog sign-in edits Onyx's own client and a discovered or own
 * client. Another saved sign-in, such as a manual OAuth client on a server
 * that matches the catalog, keeps the regular sign-in fields. */
function catalogSignIn(integration: AdminIntegrationDetail): boolean {
  const savedClient = integration.oauth_client;
  return (
    (integration.auth_method === null ||
      integration.auth_method === "oauth2") &&
    (savedClient === null ||
      savedClient.provider_mode === "onyx" ||
      savedClient.provider_mode === "discovery")
  );
}

export interface IntegrationConfigurationTabProps {
  integration: AdminIntegrationDetail;
  /** The ref of each section's focus target, from `useOpenConfiguration`,
   * so a page can open the tab at one section. */
  target: (
    section: IntegrationConfigurationSection
  ) => (element: HTMLElement | null) => void;
  /** The user's own private integration in Customize, through the member
   * routes: only its apps, the user's own sign-in and the transport. */
  own?: boolean;
  /** The tab is the one on show. The tab stays mounted while hidden, so the
   * check of the server waits until the Sign-in section first shows. */
  active?: boolean;
}

export default function IntegrationConfigurationTab({
  integration,
  target,
  own = false,
  active = true,
}: IntegrationConfigurationTabProps) {
  const t = useTranslations("admin.integrations.detail.configuration");
  const signInCopy = useTranslations("admin.integrations.signIn");
  const productsCopy = useTranslations("admin.integrations.catalog.products");
  const stateCopy = useIntegrationStateCopy();
  const saveIntegration = useSaveIntegration(integration.id, own);
  const readOnly = !own && !integration.can_manage;
  // Each draft is null until the user edits it, so the saved value shows
  // and a refetch shows another admin's change. A save sets it back to null.
  const [signInDraft, setSignIn] = useState<SignInDraft | null>(null);
  const [advancedDraft, setAdvanced] = useState<AdvancedSignIn | null>(null);
  const catalogKey =
    integration.config.shape === "mcp_server"
      ? (integration.config.catalog_key ?? null)
      : null;
  const sections = configurationSections(integration, own);
  // A catalog server keeps its own transport.
  const savedTransport: McpTransport | null =
    integration.config.shape === "mcp_server" && sections.advanced
      ? remoteTransport(integration.config.transport)
      : null;
  const [transportDraft, setTransport] = useState<McpTransport | null>(null);
  const transport = transportDraft ?? savedTransport;
  const serverUrl =
    integration.config.shape === "mcp_server"
      ? (integration.config.server_url ?? null)
      : null;
  // Configuration checks a custom MCP server once, so the Sign-in section
  // can recommend a method and a client. Only an admin can check a server.
  const detectUrl =
    active && sections.signIn && !own && !readOnly && catalogKey === null
      ? serverUrl
      : null;
  const [detection, setDetection] = useState<{
    url: string;
    probe: McpProbe;
  } | null>(null);
  const probe = detection?.url === serverUrl ? detection.probe : undefined;
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- sends the server detection request for a new URL and aborts it on cleanup
  useEffect(() => {
    if (detectUrl === null || detection?.url === detectUrl) return;
    const controller = new AbortController();
    probeServer(detectUrl, controller.signal).then(
      (found) => setDetection({ url: detectUrl, probe: found }),
      // Only a cancelled check rejects.
      () => undefined
    );
    return () => controller.abort();
    // A check holds for its URL: only a new URL checks again.
  }, [detectUrl]);
  const [showErrors, setShowErrors] = useState(false);
  // Cancel mounts the Sign-in section again, so its own choices, such as
  // custom headers, go with the draft.
  const [signInKey, setSignInKey] = useState(0);
  const [busy, setBusy] = useState(false);
  // A sign-in change that cuts off users waits until the user confirms.
  const [confirming, setConfirming] = useState<"signIn" | "advanced" | null>(
    null
  );
  const catalog = useIntegrationCatalog(catalogKey !== null);
  const entry = catalog.data?.find((candidate) => candidate.key === catalogKey);
  const usesCatalogSignIn = catalogKey !== null && catalogSignIn(integration);
  const savedSignInDraft = signInDraftFromDetail(
    integration,
    usesCatalogSignIn ? entry : undefined
  );
  const savedAdvanced: AdvancedSignIn = {
    scopes: savedSignInDraft.scopes,
    tokenEndpointAuthMethod: savedSignInDraft.tokenEndpointAuthMethod,
  };
  // The Sign-in section shows the sign-in with the Advanced section's values;
  // each section saves only its own fields.
  const signIn = {
    ...(signInDraft ?? savedSignInDraft),
    ...(advancedDraft ?? savedAdvanced),
  };
  // The saved Advanced values belong to the saved client. A new method,
  // account, client choice or client ID saves the Advanced values on the
  // page with it, because its first sign-in can need them.
  const newClient =
    !isEqual(intentOf(signIn), intentOf(savedSignInDraft)) ||
    signIn.clientId !== savedSignInDraft.clientId;
  const signInEdit = newClient ? signIn : { ...signIn, ...savedAdvanced };
  const advancedEdit = {
    ...savedSignInDraft,
    ...(advancedDraft ?? savedAdvanced),
  };
  const ownClient = !!entry && intentOf(signIn).client === "own";
  const savedOwnClient = !!entry && intentOf(savedSignInDraft).client === "own";
  // The saved products tell what the saved client serves; the catalog tells
  // what the default client serves.
  const allowed = (product: CatalogProductView) =>
    productAllowed(
      entry?.products.find((candidate) => candidate.key === product.key) ??
        product,
      ownClient
    );
  const savedProducts =
    integration.config.shape === "mcp_server"
      ? integration.config.products
      : [];
  const savedSelection = new Set(
    savedProducts
      .filter((product) => product.enabled)
      .map((product) => product.key)
  );
  const [selectionDraft, setSelectedProducts] =
    useState<ReadonlySet<string> | null>(null);
  const selectedProducts = selectionDraft ?? savedSelection;
  // A product that the client cannot serve stays off, so only the others
  // count as a change.
  const selectionChanged = savedProducts.some(
    (product) =>
      allowed(product) &&
      selectedProducts.has(product.key) !== savedSelection.has(product.key)
  );
  const productOn = (product: CatalogProductView) =>
    selectedProducts.has(product.key) && allowed(product);
  const productPicker = sections.apps && !!entry;
  const savedSignIn = signInPayload(savedSignInDraft);
  const signInChanged = !isEqual(signInPayload(signInEdit), savedSignIn);
  // One organization key that is not connected yet is typed in the Sign-in
  // section and saves with it. A typed key is for the address that it was
  // typed for, so another admin's new address drops it.
  const keyScope = [
    serverUrl,
    integration.config.shape === "openapi" ? integration.config.base_url : null,
    integration.config.shape === "graphql"
      ? integration.config.endpoint_url
      : null,
  ].join(" ");
  const [keyDraft, setKeyDraft] = useState<{
    scope: string;
    values: Record<string, string>;
    refused: boolean;
  }>({ scope: keyScope, values: {}, refused: false });
  const keyValues = keyDraft.scope === keyScope ? keyDraft.values : {};
  const keyRefused = keyDraft.scope === keyScope && keyDraft.refused;
  const showsKeys =
    !own &&
    signIn.authMethod === "api_key" &&
    signIn.authMode === "shared" &&
    !(
      integration.auth_mode === "shared" &&
      integration.auth_method === "api_key" &&
      integration.organization_status?.state === "connected"
    );
  // A sign-in save sets the template's placeholders as the fields; without
  // one, the saved fields stay, and they can list more than the placeholders.
  const keys = !showsKeys
    ? []
    : signInChanged
      ? keyFieldNames(signInEdit)
      : integration.credential_fields.map((field) => field.key);
  const keysTyped = keys.some((key) => !!keyValues[key]?.trim());
  // A switch to one organization key saves the key with it, as an add does.
  // A saved organization key that is not connected connects once typed.
  const sendsKeys =
    keysTyped ||
    (keys.length > 0 &&
      !(
        integration.auth_mode === "shared" &&
        integration.auth_method === "api_key"
      ));
  const advancedSignInChanged =
    !newClient && !isEqual(signInPayload(advancedEdit), savedSignIn);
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
  const reconnects = (draft: SignInDraft) =>
    !isEqual(
      reconnectSettings(signInPayload(draft)),
      reconnectSettings(savedSignIn)
    );

  /** The products of a catalog integration: undefined with no change, null
   * when none would stay on. */
  function productsConfig(): IntegrationConfig | null | undefined {
    const config = integration.config;
    if (config.shape !== "mcp_server" || catalogKey === null) return undefined;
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

  // Each section's Save waits for a change in that section.
  const changed: Record<Parameters<typeof save>[0], boolean> = {
    apps: selectionChanged,
    // A catalog sign-in Save also sends the apps.
    signIn:
      signInChanged || keysTyped || (catalogKey !== null && selectionChanged),
    advanced: advancedSignInChanged || transport !== savedTransport,
  };
  const unsavedChanges = useUnsavedChangesGuard({
    isDirty:
      Object.values(changed).some(Boolean) ||
      (catalogKey !== null && ownClient !== savedOwnClient),
  });

  /** Each section saves only its own part. A catalog integration's client
   * decides which products can be on, so a sign-in save sends the products
   * too. */
  async function save(part: "apps" | "signIn" | "advanced", confirmed = false) {
    const config =
      part === "advanced" &&
      integration.config.shape === "mcp_server" &&
      transport !== null &&
      transport !== savedTransport
        ? {
            shape: "mcp_server" as const,
            server_url: integration.config.server_url,
            transport,
          }
        : part === "apps" || (part === "signIn" && catalogKey !== null)
          ? productsConfig()
          : undefined;
    const signInPart = part === "signIn";
    // The sign-in fields that this section saves, if it changed them.
    const signInFields =
      signInPart && signInChanged
        ? signInEdit
        : part === "advanced" && advancedSignInChanged
          ? advancedEdit
          : null;
    if (
      config === null ||
      (signInFields && signInErrors(signInFields).length > 0) ||
      (signInPart && sendsKeys && keys.some((key) => !keyValues[key]?.trim()))
    ) {
      setShowErrors(true);
      return;
    }
    if (
      signInFields &&
      reconnects(signInFields) &&
      usersReconnect &&
      !confirmed
    ) {
      setConfirming(signInPart ? "signIn" : "advanced");
      return;
    }
    setConfirming(null);
    setBusy(true);
    try {
      const update: IntegrationUpdate = {};
      // The sign-in fields replace the stored ones, so send them only on a
      // change.
      if (signInFields) Object.assign(update, signInPayload(signInFields));
      if (config) update.config = config;
      // The key goes in the same request: a refused key saves nothing.
      if (signInPart && sendsKeys)
        update.organization_fields = Object.fromEntries(
          keys.map((key) => [key, keyValues[key] ?? ""])
        );
      if (Object.keys(update).length === 0) return;
      const saved = await saveIntegration(update);
      // A new personal sign-in starts with no key or account, so the user
      // learns why the integration is not connected now.
      const method = saved.auth_method;
      toast.success(
        update.organization_fields
          ? t("organization.connected")
          : own &&
              signInPart &&
              signInChanged &&
              saved.auth_mode === "individual" &&
              (method === "api_key" || method === "oauth2")
            ? t("signIn.ownSavedConnect", { method })
            : t("saved", { part: "other" })
      );
      // Only the saved section shows the saved values; the drafts of the
      // other sections stay. The refetch has the saved values by now.
      if (config) setSelectedProducts(null);
      if (part === "advanced") {
        setTransport(null);
        // With a new client, the Sign-in save sends the Advanced values.
        if (signInFields) setAdvanced(null);
      }
      if (signInPart) {
        setSignIn(null);
        if (newClient) setAdvanced(null);
        setKeyDraft({ scope: keyScope, values: {}, refused: false });
      }
    } catch (error) {
      // A refused key shows under the key field, where the admin fixes it.
      if (signInPart && sendsKeys && isCredentialRefusal(error))
        setKeyDraft({ scope: keyScope, values: keyValues, refused: true });
      else toast.error(fetchErrorDetail(error) ?? t("saveFailed"));
    } finally {
      setBusy(false);
    }
  }

  // A sign-in change of a saved individual sign-in makes each user connect
  // again. On the user's own integration, it disconnects the user.
  const usersReconnect = reconnectsAfterChange(integration, own) === "users";
  const disabled = busy || readOnly;

  /** Discards the drafts that the part's Save would send. */
  function cancel(part: Parameters<typeof save>[0]) {
    if (part === "advanced") {
      setTransport(null);
      setAdvanced(null);
    }
    if (part === "apps" || (part === "signIn" && catalogKey !== null))
      setSelectedProducts(null);
    if (part === "signIn") {
      setSignIn(null);
      setSignInKey(signInKey + 1);
      setKeyDraft({ scope: keyScope, values: {}, refused: false });
    }
    setShowErrors(false);
  }

  const saveOf = (
    part: Parameters<typeof save>[0],
    blocked = false
  ): DetailSectionSave | undefined =>
    readOnly
      ? undefined
      : {
          dirty: changed[part],
          busy,
          blocked,
          label: t("saveLabel", { card: part }),
          onSave: () => void save(part),
          onCancel: () => cancel(part),
        };

  // No product would stay on: none is selected, or the client serves none.
  const productsError = catalogKey !== null &&
    showErrors &&
    productsConfig() === null && (
      <Text as="p" font="secondary-body" color="status-error-05">
        {entry?.products.some((product) => productAllowed(product, ownClient))
          ? productsCopy("required")
          : (stateCopy.productReason("needs_own_client") ?? "")}
      </Text>
    );

  // Whose account the confirmed change leaves, as the dialog says it.
  const confirmTarget = intentOf(
    confirming === "advanced" ? advancedEdit : signIn
  );

  return (
    <Section gap={4} alignItems="stretch" height="auto">
      {readOnly && (
        <Text font="secondary-body" color="text-03">
          {t("readOnly")}
        </Text>
      )}
      {productPicker && (
        <DetailSection
          ref={target("apps")}
          title={productsCopy("title")}
          footer={productsError}
          save={saveOf("apps", ownClient !== savedOwnClient)}
        >
          <CatalogProductPicker
            entry={entry}
            ownClient={ownClient}
            selected={selectedProducts}
            onSelectedChange={setSelectedProducts}
            own={own}
            disabled={disabled}
          />
        </DetailSection>
      )}
      {sections.access && (
        <IntegrationAccessSection
          ref={target("access")}
          integration={integration}
        />
      )}
      {/* The user's own catalog app signs in with Connect; its client is
          the organization's. */}
      {sections.signIn && (
        <IntegrationSignInSection
          key={signInKey}
          personal={own}
          integration={integration}
          draft={signIn}
          onChange={(next) => {
            setSignIn(next);
            if (keyRefused)
              setKeyDraft({
                scope: keyScope,
                values: keyValues,
                refused: false,
              });
          }}
          keyValues={showsKeys ? keyValues : undefined}
          keyNames={keys}
          onKeyValuesChange={(values) =>
            setKeyDraft({ scope: keyScope, values, refused: false })
          }
          keyError={
            keyRefused
              ? signInCopy("keyRefused")
              : // A saved key that the service later refused needs a new one.
                integration.organization_status?.state === "needs_reconnect" &&
                  integration.auth_method === "api_key" &&
                  !keysTyped
                ? (stateCopy.adminReason(integration) ?? undefined)
                : undefined
          }
          shape={integration.shape}
          showErrors={showErrors}
          disabled={disabled}
          catalog={usesCatalogSignIn ? (entry ?? null) : undefined}
          catalogProducts={selectedProducts}
          probe={probe}
          ref={target("signIn")}
          footer={!productPicker && productsError}
          save={saveOf("signIn")}
        />
      )}
      <IntegrationAdvancedSection
        ref={target("advanced")}
        signIn={sections.signIn ? signIn : null}
        onSignInChange={(next) =>
          setAdvanced({
            scopes: next.scopes,
            tokenEndpointAuthMethod: next.tokenEndpointAuthMethod,
          })
        }
        transport={transport}
        onTransportChange={setTransport}
        serverAuthentication={
          (probe?.kind === "oauth"
            ? probe.discovery.token_endpoint_auth_method
            : null) ??
          integration.oauth_client?.token_endpoint_auth_method ??
          null
        }
        disabled={disabled}
        transportNote={t("connection.transportNote")}
        save={saveOf("advanced")}
      />
      {confirming && (
        <ConfirmationModalLayout
          icon={SvgAlertTriangle}
          color="warning"
          title={t("signIn.confirm.title")}
          onClose={busy ? undefined : () => setConfirming(null)}
          submit={
            <Button disabled={busy} onClick={() => void save(confirming, true)}>
              {t("signIn.confirm.submit")}
            </Button>
          }
        >
          {!own
            ? t("signIn.confirm.description", {
                name: integration.name,
                target:
                  confirmTarget.method === "api_key" &&
                  confirmTarget.account === "shared"
                    ? "api_shared"
                    : (confirmTarget.account ?? confirmTarget.method),
              })
            : signIn.authMode === "none"
              ? t("signIn.confirm.ownNoSignIn", { name: integration.name })
              : t("signIn.confirm.ownDescription", { name: integration.name })}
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
