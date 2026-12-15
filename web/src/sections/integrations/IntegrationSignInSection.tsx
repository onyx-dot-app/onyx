"use client";

import { useEffect, useState, type ReactNode, type Ref } from "react";
import isEqual from "lodash/isEqual";
import { useTranslations } from "next-intl";
import {
  Badge,
  Button,
  Card,
  CopyButton,
  InputPasswordTypeIn,
  InputSingleSelect,
  InputTypeIn,
  MessageCard,
  Tabs,
  Text,
} from "@opal/components";
import { SvgExternalLink, SvgPlus, SvgTrash, SvgXCircle } from "@opal/icons";
import {
  ConfirmationModalLayout,
  Content,
  InputVertical,
  Section,
  toast,
} from "@opal/layouts";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { Permission } from "@/lib/types";
import { fetchErrorDetail, isCredentialRefusal } from "@/lib/fetcher";
import { connectWithOAuth } from "@/lib/integrations/connect";
import {
  useCatalogSignInScopes,
  useRefreshIntegration,
} from "@/lib/integrations/hooks";
import {
  deleteOrganizationConnection,
  saveOrganizationConnection,
  startOrganizationOAuth,
} from "@/lib/integrations/svc";
import type {
  AdminIntegrationDetail,
  CatalogIntegrationView,
  IntegrationAuthMethod,
  IntegrationShape,
} from "@/lib/integrations/types";
import {
  integrationDetailHref,
  ownClientRequired,
} from "@/lib/integrations/utils";
import { oauthFailureMessage } from "@/lib/oauth/launch";
import type { RichStr } from "@opal/types";
import CredentialFieldInputs from "@/sections/integrations/CredentialFieldInputs";
import IntegrationSection, {
  type IntegrationSectionSave,
} from "@/sections/integrations/IntegrationSection";
import { useIntegrationStateCopy } from "@/sections/integrations/integrationLabels";
import {
  draftOf,
  intentOf,
  isHttpsUrl,
  keyFieldNames,
  mcpDetected,
  mcpRegistrationUnavailable,
  mcpSignIn,
  normalizedUrl,
  PROVIDER_MODES,
  SIGN_IN_METHODS,
  signInErrors,
  usesClientFields,
  type HeaderDraft,
  type McpProbe,
  type SignInAccount,
  type SignInClient,
  type SignInDraft,
  type SignInMethod,
} from "@/sections/integrations/signIn";

/** The methods of a personal integration: it signs in as its creator. One
 * key or account for the organization is set up only in the Admin panel. */
const PERSONAL_METHODS: readonly SignInMethod[] = ["none", "api_key", "oauth"];

const KEY = "{api_key}";
/** The ways to send an API key, as a header template each. */
const SEND_AS = {
  bearer: () => [{ name: "Authorization", value: `Bearer ${KEY}` }],
  plain: () => [{ name: "Authorization", value: KEY }],
  header: (name: string) => [{ name, value: KEY }],
} satisfies Record<string, (name: string) => HeaderDraft[]>;
type SendAs = keyof typeof SEND_AS | "custom";
const isSimple = (value: string): value is keyof typeof SEND_AS =>
  value in SEND_AS;

function sendAsOf({ headers: [only, ...rest] }: SignInDraft): SendAs {
  if (!only || rest.length > 0) return "custom";
  const authorization = only.name.trim().toLowerCase() === "authorization";
  const value = only.value.trim();
  if (authorization && value === `Bearer ${KEY}`) return "bearer";
  if (authorization && value === KEY) return "plain";
  return !authorization && value === KEY ? "header" : "custom";
}

interface IntegrationSignInSectionProps {
  draft: SignInDraft;
  onChange: (draft: SignInDraft) => void;
  shape: IntegrationShape;
  showErrors: boolean;
  disabled: boolean;
  /** A catalog app: OAuth only, with the catalog's clients as the OAuth
   * client choices. Null while the catalog entry loads. */
  catalog?: CatalogIntegrationView | null;
  /** The products of a catalog app that are selected: a step that shows the
   * scopes lists the scopes of these. */
  catalogProducts?: ReadonlySet<string>;
  /** The user's own integration: only the creator's own sign-in. */
  personal?: boolean;
  /** The saved integration on Configuration. Without it, the section is part
   * of an add. */
  integration?: AdminIntegrationDetail;
  /** The key typed with the add: one key for everyone, or the creator's own
   * key on a personal integration. */
  keyValues?: Record<string, string>;
  onKeyValuesChange?: (values: Record<string, string>) => void;
  /** The service refused the key: shown under the first key field. */
  keyError?: string;
  /** What the check of the MCP server found. */
  probe?: McpProbe;
  /** The method that an API spec names, marked Recommended. */
  detected?: SignInMethod;
  /** The user cannot add integrations, which the forbidden notice says. */
  cannotAdd?: boolean;
  /** The section card, which takes focus when a page opens the section. */
  ref?: Ref<HTMLDivElement>;
  /** The section's Cancel and Save, shown with its note while it has
   * unsaved changes. */
  save?: IntegrationSectionSave;
  /** Right-aligned footer content, such as an error. */
  footer?: ReactNode;
  /** Why an add failed, in product language. */
  error?: string;
}

/** The sign-in as the admin thinks of it: the method, whose account Onyx
 * uses, and the OAuth client, each shown only when there is a choice. */
export default function IntegrationSignInSection(
  props: IntegrationSignInSectionProps
) {
  const {
    draft,
    disabled,
    showErrors,
    keyValues,
    integration,
    catalog,
    probe,
    ref,
  } = props;
  const personal = props.personal ?? false;
  const t = useTranslations("admin.integrations.signIn");
  const probeCopy = useTranslations("admin.integrations.add.mcp.probe");
  const configCopy = useTranslations("admin.integrations.detail.configuration");
  const { isGlobalHolder } = usePermissionAuthority(Permission.MANAGE_ACTIONS);
  // The choice that the user made stays while they type: a custom header
  // named "Authorization..." is not the Authorization choice. It holds the
  // headers that the section last sent, by value, because a page composes a
  // new draft object from them. Other headers from outside the section, such
  // as a save, drop the choice.
  const [chosen, setChosen] = useState<{
    as: SendAs;
    headers: HeaderDraft[];
  } | null>(null);
  const serverUrl =
    integration?.config.shape === "mcp_server"
      ? (integration.config.server_url ?? "")
      : null;
  const sendAs =
    chosen && isEqual(chosen.headers, draft.headers)
      ? chosen.as
      : sendAsOf(draft);
  const intent = intentOf(draft);
  const detected = probe ? mcpDetected(probe) : props.detected;
  const registrationUnavailable = probe
    ? mcpRegistrationUnavailable(probe)
    : undefined;
  // The endpoints that the server published, for a client whose endpoints
  // the admin enters, and the client that suits the server.
  const found =
    probe && probe.kind !== "unreachable" ? mcpSignIn(probe) : undefined;
  const recommendedClient =
    probe?.kind === "oauth" && catalog === undefined
      ? found?.client
      : undefined;

  const shapeMethods: readonly IntegrationAuthMethod[] =
    catalog !== undefined ? [] : SIGN_IN_METHODS[props.shape];
  const methods = (
    [
      catalog === undefined && "none",
      shapeMethods.includes("api_key") && "api_key",
      (catalog !== undefined || shapeMethods.includes("oauth2")) && "oauth",
      // The server lets only an organization-wide action manager pick Onyx
      // login. A saved Onyx login stays, so a switch away can come back.
      shapeMethods.includes("onyx_login") &&
        (isGlobalHolder || integration?.auth_method === "onyx_login") &&
        "onyx_login",
    ] as const
  ).filter(
    (method): method is SignInMethod =>
      method !== false &&
      // A personal integration saved with another sign-in keeps showing it.
      (!personal ||
        PERSONAL_METHODS.includes(method) ||
        method === intent.method)
  );
  const accountsOf = (method: SignInMethod): SignInAccount[] =>
    (method === "api_key"
      ? (["shared", "individual"] as const)
      : method === "oauth"
        ? shapeMethods.includes("client_credentials")
          ? (["individual", "shared", "machine"] as const)
          : (["individual", "shared"] as const)
        : []
    ).filter(
      (account) =>
        !personal || account === "individual" || account === intent.account
    );
  const accounts = accountsOf(intent.method);
  // Onyx's own client or the organization's own app for a catalog app;
  // otherwise automatic registration, an own client at the published
  // endpoints, or every detail by hand. Only an MCP server publishes them.
  const clients: SignInClient[] =
    catalog === undefined
      ? PROVIDER_MODES[props.shape].includes("discovery")
        ? ["discovery", "own", "manual"]
        : ["manual"]
      : catalog?.needs_oauth_client
        ? ownClientRequired(catalog)
          ? ["own"]
          : ["onyx", "own"]
        : [];

  function onChange(next: SignInDraft) {
    setChosen((current) => current && { as: sendAs, headers: next.headers });
    props.onChange(next);
  }
  const update = (patch: Partial<SignInDraft>) =>
    onChange({ ...draft, ...patch });

  // What the check found shows as the Recommended options; only a check
  // that found no answer is a notice.
  const warning =
    probe?.kind === "auth_unknown"
      ? probeCopy("authUnknown")
      : probe?.kind === "unreachable"
        ? probeCopy("unreachable")
        : probe?.kind === "forbidden"
          ? probeCopy(props.cannotAdd ? "forbiddenCannotAdd" : "forbidden")
          : null;

  // The key is typed with the add when one key is for everyone, or when the
  // key is the creator's own.
  const keyWithAdd =
    !integration &&
    intent.method === "api_key" &&
    (personal ? draft.authMode === "individual" : draft.authMode === "shared");
  const keyTitle = (key: string) =>
    key !== "api_key" ? key : personal ? t("personalKeyTitle") : t("keyTitle");

  return (
    <IntegrationSection
      ref={ref}
      title={t("title")}
      note={
        integration &&
        integration.auth_mode !== "none" && (
          <Text as="p" font="secondary-body" color="text-03">
            {draft.authMethod === "client_credentials"
              ? configCopy("signIn.clientCredentialsDescription")
              : personal
                ? configCopy("signIn.ownDescription")
                : configCopy("signIn.description")}
          </Text>
        )
      }
      save={props.save}
      footer={props.footer}
    >
      {methods.length > 1 && (
        <InputVertical title={t("method.title")}>
          <InputSingleSelect
            placeholder={t("method.title")}
            value={intent.method}
            disabled={disabled}
            options={methods.map((method) => ({
              value: method,
              title: t("method.option", { method }),
              description:
                personal && PERSONAL_METHODS.includes(method)
                  ? integration
                    ? t("method.personalSavedDescription", { method })
                    : t("method.personalDescription", { method })
                  : t("method.description", { method }),
              tag:
                method === detected
                  ? { title: t("recommended"), color: "success" }
                  : undefined,
            }))}
            rightChildren={
              intent.method === detected && (
                <Badge title={t("recommended")} color="success" />
              )
            }
            onValueChange={(value) => {
              const method = methods.find((option) => option === value);
              if (method && method !== intent.method)
                onChange(
                  draftOf(
                    {
                      method,
                      account: accountsOf(method)[0] ?? null,
                      client: null,
                    },
                    draft,
                    found
                  )
                );
            }}
          />
        </InputVertical>
      )}
      {accounts.length > 1 && intent.account && (
        <InputVertical
          title={t("account.title")}
          subDescription={t("account.description", {
            account:
              intent.method === "api_key"
                ? `api_${intent.account}`
                : intent.account,
          })}
        >
          <Tabs
            value={intent.account}
            onValueChange={(value) => {
              const account = accounts.find((option) => option === value);
              if (account && account !== intent.account)
                onChange(draftOf({ ...intent, account }, draft, found));
            }}
          >
            <Tabs.List aria-label={t("account.title")}>
              {accounts.map((account) => (
                <Tabs.Trigger key={account} value={account} disabled={disabled}>
                  {t("account.option", { account })}
                </Tabs.Trigger>
              ))}
            </Tabs.List>
          </Tabs>
        </InputVertical>
      )}
      {intent.method === "api_key" && (
        <>
          <InputVertical title={t("sendAsTitle")}>
            <InputSingleSelect
              placeholder={t("sendAsTitle")}
              value={sendAs}
              disabled={disabled}
              options={(["bearer", "plain", "header", "custom"] as const).map(
                (value) => ({ value, title: t("sendAsOption", { as: value }) })
              )}
              onValueChange={(value) => {
                if (value !== "custom" && !isSimple(value)) return;
                // A custom pick keeps the headers, and it still becomes the
                // draft, so the choice holds when the page renders the
                // saved draft again.
                const next = isSimple(value)
                  ? { ...draft, headers: SEND_AS[value]("") }
                  : { ...draft };
                setChosen({ as: value, headers: next.headers });
                props.onChange(next);
              }}
            />
          </InputVertical>
          {sendAs === "header" && (
            <InputVertical
              title={t("header.name.title")}
              error={
                showErrors && signInErrors(draft).includes("headerName")
                  ? t("header.name.error")
                  : undefined
              }
            >
              <InputTypeIn
                aria-label={t("header.name.title")}
                aria-required
                placeholder={t("header.name.placeholder")}
                value={draft.headers[0]?.name ?? ""}
                variant={disabled ? "disabled" : "primary"}
                onChange={(event) =>
                  update({ headers: SEND_AS.header(event.target.value) })
                }
              />
            </InputVertical>
          )}
          {sendAs === "custom" && (
            <HeaderTemplateFields
              draft={draft}
              onChange={onChange}
              showErrors={showErrors}
              disabled={disabled}
            />
          )}
          {keyWithAdd &&
            keyValues &&
            keyFieldNames(draft).map((key, index) => (
              <InputVertical
                key={key}
                title={keyTitle(key)}
                error={
                  showErrors && !keyValues[key]?.trim()
                    ? t("keyRequired")
                    : index === 0
                      ? props.keyError
                      : undefined
                }
              >
                <InputPasswordTypeIn
                  aria-label={keyTitle(key)}
                  aria-required
                  value={keyValues[key] ?? ""}
                  disabled={disabled}
                  onChange={(event) =>
                    props.onKeyValuesChange?.({
                      ...keyValues,
                      [key]: event.target.value,
                    })
                  }
                />
              </InputVertical>
            ))}
        </>
      )}
      {intent.method === "oauth" && (
        <OAuthClientFields
          draft={draft}
          onChange={onChange}
          shape={props.shape}
          showErrors={showErrors}
          disabled={disabled}
          catalog={catalog}
          catalogProducts={props.catalogProducts}
          clients={intent.account === "machine" ? [] : clients}
          registrationUnavailable={registrationUnavailable}
          recommended={recommendedClient}
          onClientChange={(client) =>
            onChange(draftOf({ ...intent, client }, draft, found))
          }
        />
      )}
      {!integration &&
        !personal &&
        intent.method === "oauth" &&
        intent.account === "shared" && (
          <Text as="p" font="secondary-body" color="text-03">
            {t("afterAdd")}
          </Text>
        )}
      {integration &&
        !personal &&
        integration.auth_mode === "shared" &&
        integration.auth_method !== null &&
        integration.auth_mode === draft.authMode &&
        integration.auth_method === draft.authMethod && (
          <OrganizationAccountRow
            // A value typed for the organization is for the server and
            // sign-in that it was entered for.
            key={[
              serverUrl,
              integration.config.shape === "openapi"
                ? integration.config.base_url
                : null,
              integration.config.shape === "graphql"
                ? integration.config.endpoint_url
                : null,
              integration.auth_mode,
              integration.auth_method,
            ].join(" ")}
            integration={integration}
            disabled={disabled}
          />
        )}
      {warning && <MessageCard variant="warning" title={warning} />}
      {props.error && <MessageCard variant="warning" title={props.error} />}
    </IntegrationSection>
  );
}

interface HeaderTemplateFieldsProps {
  draft: SignInDraft;
  onChange: (draft: SignInDraft) => void;
  showErrors: boolean;
  disabled: boolean;
}

/** The header rows of a custom header template. */
function HeaderTemplateFields({
  draft,
  onChange,
  showErrors,
  disabled,
}: HeaderTemplateFieldsProps) {
  const t = useTranslations("admin.integrations.signIn");
  const errors = showErrors ? signInErrors(draft) : [];
  const variant = disabled ? "disabled" : "primary";
  const update = (headers: HeaderDraft[]) => onChange({ ...draft, headers });
  const updateHeader = (index: number, patch: Partial<HeaderDraft>) =>
    update(
      draft.headers.map((header, other) =>
        other === index ? { ...header, ...patch } : header
      )
    );

  return (
    <>
      {draft.headers.map((header, index) => {
        const suffix = index === 0 ? "" : ` ${index + 1}`;
        const last = index === draft.headers.length - 1;
        const name = header.name.trim().toLowerCase();
        const repeated = draft.headers
          .slice(0, index)
          .some((other) => other.name.trim().toLowerCase() === name);
        return (
          <Section key={index} gap={2} alignItems="stretch" height="auto">
            <InputVertical
              title={t("header.name.title")}
              error={
                !name && errors.includes("headerName")
                  ? t("header.name.error")
                  : repeated && errors.includes("headerDuplicate")
                    ? t("header.name.duplicate")
                    : undefined
              }
            >
              <Section
                flexDirection="row"
                gap={1}
                alignItems="center"
                height="auto"
              >
                <InputTypeIn
                  aria-label={t("header.name.title") + suffix}
                  placeholder={t("header.name.placeholder")}
                  value={header.name}
                  variant={variant}
                  onChange={(event) =>
                    updateHeader(index, { name: event.target.value })
                  }
                />
                {draft.headers.length > 1 && (
                  <Button
                    size="sm"
                    prominence="tertiary"
                    icon={SvgTrash}
                    disabled={disabled}
                    aria-label={t("header.remove", {
                      name: header.name || String(index + 1),
                    })}
                    onClick={() =>
                      update(
                        draft.headers.filter((_, other) => other !== index)
                      )
                    }
                  />
                )}
              </Section>
            </InputVertical>
            <InputVertical
              title={t("header.value.title")}
              description={
                last
                  ? t("header.value.description", { example: "{api_key}" })
                  : undefined
              }
              error={
                last && errors.includes("headerValue")
                  ? t("header.value.error", { example: "{api_key}" })
                  : undefined
              }
            >
              <InputTypeIn
                aria-label={t("header.value.title") + suffix}
                placeholder={t("header.value.placeholder", {
                  example: "Bearer {api_key}",
                })}
                value={header.value}
                variant={variant}
                onChange={(event) =>
                  updateHeader(index, { value: event.target.value })
                }
              />
            </InputVertical>
          </Section>
        );
      })}
      <Section alignItems="start" height="auto">
        <Button
          size="sm"
          prominence="secondary"
          icon={SvgPlus}
          disabled={disabled}
          onClick={() => update([...draft.headers, { name: "", value: "" }])}
        >
          {t("header.add")}
        </Button>
      </Section>
    </>
  );
}

interface OAuthClientFieldsProps {
  draft: SignInDraft;
  onChange: (draft: SignInDraft) => void;
  shape: IntegrationShape;
  showErrors: boolean;
  disabled: boolean;
  catalog: CatalogIntegrationView | null | undefined;
  catalogProducts: ReadonlySet<string> | undefined;
  clients: SignInClient[];
  registrationUnavailable: "unsupported" | "noAnswer" | undefined;
  /** The client that suits what the check of the server found. */
  recommended: SignInClient | undefined;
  onClientChange: (client: SignInClient) => void;
}

/** The OAuth client choice of Level 3 and one block for a client that the
 * admin enters, with the catalog's console steps above it. The Advanced
 * section holds the client's scopes and client authentication. */
function OAuthClientFields({
  draft,
  onChange,
  shape,
  showErrors,
  disabled,
  catalog,
  catalogProducts,
  clients,
  registrationUnavailable,
  recommended,
  onClientChange,
}: OAuthClientFieldsProps) {
  const t = useTranslations("admin.integrations.signIn");
  const catalogCopy = useTranslations("admin.integrations.catalog");
  // Onyx builds the redirect URI from WEB_DOMAIN, the address users open.
  const [origin, setOrigin] = useState("");
  useEffect(() => setOrigin(window.location.origin), []);
  const errors = showErrors ? signInErrors(draft) : [];
  const variant = disabled ? "disabled" : "primary";
  const update = (patch: Partial<SignInDraft>) =>
    onChange({ ...draft, ...patch });
  const isCatalog = catalog !== undefined;
  const client = intentOf(draft).client;
  const machine = draft.authMethod === "client_credentials";
  // The admin enters the endpoints of a manual client; an own client reads
  // them from the server.
  const entered = usesClientFields(draft);
  const ownClient = client === "own";
  const scopes = useCatalogSignInScopes(
    catalog?.key ?? "",
    (catalog?.products ?? [])
      .map((product) => product.key)
      .filter((key) => catalogProducts?.has(key)),
    !!catalog &&
      ownClient &&
      catalog.setup_steps.some((step) => step.shows === "scopes")
  );
  // A catalog step shows the value that it names, inside the step.
  const stepValue = (
    shows: NonNullable<CatalogIntegrationView["setup_steps"][number]["shows"]>
  ) => {
    if (!catalog) return null;
    if (shows === "redirect_uri")
      return (
        <CopyField
          label={catalogCopy("steps.redirectUri")}
          copyLabel={catalogCopy("steps.copyRedirectUri")}
          value={catalog.redirect_uri}
        />
      );
    if (shows === "enable_command")
      return (
        catalog.enable_command && (
          <CopyField
            label={catalogCopy("steps.enableCommand")}
            copyLabel={catalogCopy("steps.copyEnableCommand")}
            value={catalog.enable_command}
          />
        )
      );
    if (scopes.error)
      return (
        <Text as="p" font="secondary-body" color="status-error-05">
          {catalogCopy("steps.scopesFailed")}
        </Text>
      );
    if (scopes.data)
      return (
        <CopyField
          label={catalogCopy("steps.scopes")}
          copyLabel={catalogCopy("steps.copyScopes")}
          value={scopes.data.join(", ")}
          copyText={scopes.data.join(",")}
        />
      );
    return (
      scopes.isLoading && (
        <Text as="p" font="secondary-body" color="text-03">
          {catalogCopy("steps.scopesLoading")}
        </Text>
      )
    );
  };
  const catalogSteps = catalog && catalog.setup_steps.length > 0 && (
    <ol className="list-decimal ps-5 space-y-2 font-secondary-body marker:text-text-03">
      {catalog.setup_steps.map((step) => (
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
                  {catalogCopy("steps.open")}
                </Button>
              )}
            </Section>
            {step.shows && stepValue(step.shows)}
          </Section>
        </li>
      ))}
    </ol>
  );

  function urlError(
    field: "authorizationUrl" | "tokenUrl",
    value: string
  ): string | undefined {
    // An http URL shows its error at once: the server never takes it.
    if (normalizedUrl(value) && !isHttpsUrl(value))
      return t("oauth.httpsError");
    return errors.includes(field) ? t("oauth.urlError") : undefined;
  }

  const endpointField = (field: "authorizationUrl" | "tokenUrl") => (
    <InputVertical
      title={t(`oauth.${field}`)}
      error={urlError(field, draft[field])}
    >
      <InputTypeIn
        aria-label={t(`oauth.${field}`)}
        placeholder={t("oauth.urlPlaceholder")}
        value={draft[field]}
        variant={variant}
        onChange={(event) => update({ [field]: event.target.value })}
      />
    </InputVertical>
  );

  return (
    <>
      {/* An app that needs no client can still need an approval in the
          vendor's workspace before users connect. */}
      {catalog && !catalog.needs_oauth_client && catalogSteps && (
        <Section gap={4} alignItems="stretch" height="auto">
          <Content
            font="main-ui-action"
            title={catalogCopy("steps.beforeConnectTitle")}
            description={catalogCopy("steps.beforeConnectDescription", {
              name: catalog.name,
            })}
          />
          {catalogSteps}
        </Section>
      )}
      {clients.length > 1 && (
        <InputVertical title={t("oauth.providerMode.title")}>
          <InputSingleSelect
            placeholder={t("oauth.providerMode.title")}
            value={client ?? ""}
            defaultOption={clients[0]}
            disabled={disabled}
            options={clients.map((option) => {
              // Registration and an own client need the server's metadata.
              const unavailable =
                !isCatalog &&
                (option === "discovery" ||
                  (option === "own" && registrationUnavailable === "noAnswer"))
                  ? registrationUnavailable
                  : undefined;
              return {
                value: option,
                title: t("oauth.providerMode.option", { mode: option }),
                // The reason sits in the option, where the admin reads it.
                description: unavailable
                  ? t(`oauth.providerMode.${unavailable}`)
                  : t("oauth.providerMode.optionDescription", {
                      mode: option,
                    }),
                disabled: !!unavailable,
                tag:
                  option === recommended
                    ? { title: t("recommended"), color: "success" as const }
                    : undefined,
              };
            })}
            rightChildren={
              client !== null &&
              client === recommended && (
                <Badge title={t("recommended")} color="success" />
              )
            }
            onValueChange={(value) => {
              const next = clients.find((option) => option === value);
              if (next && next !== client) onClientChange(next);
            }}
          />
        </InputVertical>
      )}
      {(ownClient || entered) && catalog !== null && (
        <>
          {catalog && ownClientRequired(catalog) && (
            <Content
              font="main-ui-action"
              title={catalogCopy("steps.title")}
              description={catalogCopy("steps.description")}
            />
          )}
          {catalogSteps}
          {/* A catalog step shows the redirect URI that it names. Machine
              to machine has no redirect: no one signs in. */}
          {!catalog && !machine && (
            <CopyField
              label={catalogCopy("steps.redirectUri")}
              description={catalogCopy("steps.redirectUriDescription")}
              copyLabel={catalogCopy("steps.copyRedirectUri")}
              value={`${origin}${
                shape === "mcp_server"
                  ? "/mcp/oauth/callback"
                  : "/oauth-config/callback"
              }`}
            />
          )}
          {entered && !machine && endpointField("authorizationUrl")}
          {entered && endpointField("tokenUrl")}
          <InputVertical
            title={t("oauth.clientId")}
            error={
              errors.includes("clientId") ? t("oauth.clientIdError") : undefined
            }
          >
            <InputTypeIn
              aria-label={t("oauth.clientId")}
              placeholder={t("oauth.clientIdPlaceholder")}
              value={draft.clientId}
              variant={variant}
              onChange={(event) => update({ clientId: event.target.value })}
            />
          </InputVertical>
          <InputVertical
            title={t("oauth.clientSecret")}
            error={
              errors.includes("clientSecret")
                ? t("oauth.clientSecretError")
                : undefined
            }
          >
            <InputPasswordTypeIn
              aria-label={t("oauth.clientSecret")}
              placeholder={t("oauth.clientSecretPlaceholder")}
              value={draft.clientSecret}
              existingValue={draft.storedClientSecret ?? undefined}
              disabled={disabled}
              onChange={(event) => update({ clientSecret: event.target.value })}
            />
          </InputVertical>
        </>
      )}
    </>
  );
}

interface CopyFieldProps {
  label: string;
  copyLabel: string;
  value: string;
  /** What the copy button copies, when it differs from the shown value. */
  copyText?: string;
  description?: string | RichStr;
}

/** A value to paste into the vendor's console, in a muted block apart from
 * the fields that the admin fills. */
function CopyField({
  label,
  copyLabel,
  value,
  copyText = value,
  description,
}: CopyFieldProps) {
  return (
    <Card padding={2} color="background-tint-01">
      <InputVertical title={label} description={description} mutedTitle>
        <InputTypeIn
          aria-label={label}
          value={value}
          variant="readOnly"
          monospace
          rightChildren={
            <CopyButton
              size="sm"
              aria-label={copyLabel}
              getCopyText={() => copyText}
            />
          }
        />
      </InputVertical>
    </Card>
  );
}

interface OrganizationAccountRowProps {
  integration: AdminIntegrationDetail;
  disabled: boolean;
}

/** The saved organization account of "One account" or "Machine to
 * machine": its state, the key it needs, and Connect or Disconnect. */
function OrganizationAccountRow({
  integration,
  disabled: blocked,
}: OrganizationAccountRowProps) {
  const t = useTranslations("admin.integrations.detail.configuration");
  const signInCopy = useTranslations("admin.integrations.signIn");
  const stateCopy = useIntegrationStateCopy();
  const refresh = useRefreshIntegration(integration.id);
  const [fields, setFields] = useState<Record<string, string>>({});
  const [keyRefused, setKeyRefused] = useState(false);
  const [busy, setBusy] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const disabled = blocked || busy;
  const state = integration.organization_status?.state;
  const reconnect = state === "needs_reconnect";
  // The users of a Required integration call with the organization account,
  // so the server keeps it connected.
  const required =
    integration.state === "required" ||
    integration.group_settings.some((setting) => setting.state === "required");
  const reason = stateCopy.adminReason(integration);

  async function connectWithFields() {
    setBusy(true);
    setKeyRefused(false);
    try {
      // Only the fields of the saved header template go; a value typed for a
      // placeholder that a sign-in save removed stays behind.
      await saveOrganizationConnection(
        integration.id,
        Object.fromEntries(
          integration.credential_fields.map((field) => [
            field.key,
            fields[field.key] ?? "",
          ])
        )
      );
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
    setConfirming(false);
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

  return (
    <>
      <Section
        role="group"
        aria-label={t("organization.title")}
        gap={2}
        alignItems="stretch"
        height="auto"
      >
        <Section
          flexDirection="row"
          justifyContent="between"
          alignItems="center"
          gap={2}
          height="auto"
        >
          <Section gap={0.25} alignItems="start" height="auto">
            <Content
              font="main-ui-action"
              title={t("organization.title")}
              description={t("organization.description")}
            />
            <Text
              as="p"
              font="secondary-body"
              color={
                reconnect
                  ? "status-warning-05"
                  : stateCopy.memberColor(
                      state === "connected" ? "connected" : "not_connected"
                    )
              }
            >
              {stateCopy.organizationLabel(state)}
            </Text>
            {reason && (
              <Text as="p" font="secondary-body" color="text-03">
                {reason}
              </Text>
            )}
          </Section>
          <Section
            flexDirection="row"
            justifyContent="end"
            gap={2}
            width="auto"
            height="auto"
          >
            {integration.auth_method === "client_credentials" ? (
              // Onyx gets the token itself; this asks for a new one now.
              <Button
                prominence={state === "connected" ? "secondary" : "primary"}
                disabled={disabled}
                onClick={() => void connectWithFields()}
              >
                {t("organization.newToken")}
              </Button>
            ) : state !== "connected" ? null : required ? null : (
              <Button
                prominence="secondary"
                disabled={disabled}
                onClick={() => setConfirming(true)}
              >
                {t("organization.disconnect")}
              </Button>
            )}
            {state !== "connected" &&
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
        {state === "connected" &&
          required &&
          integration.auth_method !== "client_credentials" && (
            <Text as="p" font="secondary-body" color="text-03">
              {t("organization.requiredNoDisconnect")}
            </Text>
          )}
        {state !== "connected" && integration.auth_method === "api_key" && (
          <CredentialFieldInputs
            fields={integration.credential_fields}
            values={fields}
            onChange={(values) => {
              setFields(values);
              setKeyRefused(false);
            }}
            disabled={disabled}
            error={(field) =>
              keyRefused && field.key === integration.credential_fields[0]?.key
                ? signInCopy("keyRefused")
                : undefined
            }
          />
        )}
      </Section>
      {confirming && (
        <ConfirmationModalLayout
          icon={SvgXCircle}
          color="error"
          title={t("organization.confirmDisconnect.title")}
          onClose={busy ? undefined : () => setConfirming(false)}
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
    </>
  );
}
