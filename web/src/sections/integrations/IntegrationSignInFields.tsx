"use client";

import { useEffect, useState, type ReactNode } from "react";
import { useTranslations } from "next-intl";
import {
  Button,
  Card,
  Collapsible,
  InputPasswordTypeIn,
  InputSingleSelect,
  InputTypeIn,
  SelectCard,
  Text,
} from "@opal/components";
import { SvgPlus, SvgTrash } from "@opal/icons";
import { Content, InputVertical, Section } from "@opal/layouts";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { Permission } from "@/lib/types";
import type {
  IntegrationAuthMethod,
  IntegrationShape,
  OAuthTokenEndpointAuthMethod,
} from "@/lib/integrations/types";
import { CopyField } from "@/sections/integrations/CatalogClientFields";
import {
  headerPlaceholders,
  isHttpsUrl,
  normalizedUrl,
  PROVIDER_MODES,
  signInErrors,
  usesClientFields,
  type HeaderDraft,
  type SignInDraft,
} from "@/sections/integrations/signIn";

const AUTOMATIC_CLIENT_AUTHENTICATION = "automatic";

/** The client authentication choices. Automatic sends no method, so the
 * server's metadata picks it. */
const CLIENT_AUTHENTICATION_OPTIONS = [
  { value: AUTOMATIC_CLIENT_AUTHENTICATION, label: "automatic", method: null },
  {
    value: "client_secret_basic",
    label: "basic",
    method: "client_secret_basic",
  },
  { value: "client_secret_post", label: "body", method: "client_secret_post" },
] as const satisfies readonly {
  value: string;
  label: string;
  method: OAuthTokenEndpointAuthMethod | null;
}[];

/** The sign-in options, in the order the card lists them: each sets one
 * method and who signs in. */
const OPTIONS = [
  { key: "none", method: null, mode: "none" },
  { key: "api_shared", method: "api_key", mode: "shared" },
  { key: "api_individual", method: "api_key", mode: "individual" },
  { key: "oauth_individual", method: "oauth2", mode: "individual" },
  { key: "oauth_shared", method: "oauth2", mode: "shared" },
  { key: "machine", method: "client_credentials", mode: "shared" },
  { key: "onyx_login", method: "onyx_login", mode: "individual" },
] as const satisfies readonly {
  key: string;
  method: IntegrationAuthMethod | null;
  mode: SignInDraft["authMode"];
}[];
export type SignInOption = (typeof OPTIONS)[number]["key"];

/** The options of a personal integration: it signs in as its creator. One
 * key or account for the organization is set up only in the Admin panel. */
const PERSONAL_OPTIONS: readonly SignInOption[] = [
  "none",
  "api_individual",
  "oauth_individual",
];

/** A sign-in for a personal integration: one for the organization becomes
 * the creator's own. */
export function personalSignIn(draft: SignInDraft): SignInDraft {
  if (draft.authMode !== "shared") return draft;
  return draft.authMethod === "api_key" || draft.authMethod === "oauth2"
    ? { ...draft, authMode: "individual" }
    : { ...draft, authMode: "none" };
}

export function signInOptionOf({
  authMode,
  authMethod,
}: SignInDraft): SignInOption {
  return (
    OPTIONS.find(
      (option) =>
        option.mode === authMode &&
        (authMode === "none" || option.method === authMethod)
    ) ?? OPTIONS[0]
  ).key;
}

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

function sameHeaders(a: HeaderDraft[], b: HeaderDraft[]): boolean {
  return (
    a.length === b.length &&
    a.every(
      (header, index) =>
        header.name === b[index]?.name && header.value === b[index]?.value
    )
  );
}

/** The credentials that the header template asks for, by placeholder. */
export function keyFieldNames({ headers }: SignInDraft): string[] {
  return headerPlaceholders(headers.map((header) => header.value));
}

interface IntegrationSignInFieldsProps {
  draft: SignInDraft;
  onChange: (draft: SignInDraft) => void;
  methods: readonly IntegrationAuthMethod[];
  shape: IntegrationShape;
  showErrors: boolean;
  disabled: boolean;
  /** The integration works only with a sign-in, so "none" is not offered. */
  requiresSignIn?: boolean;
  /** The key typed with the add: one key for everyone, or the creator's own
   * key on a personal integration. Left out where the connection has its own
   * card. */
  keyValues?: Record<string, string>;
  onKeyValuesChange?: (values: Record<string, string>) => void;
  /** The service refused the key: shown under the first key field. */
  keyError?: string;
  /** Replaces the OAuth client fields, as a catalog app does. */
  oauthClient?: ReactNode;
  footer?: ReactNode;
  /** The option that Onyx found, marked Detected. */
  detected?: SignInOption;
  /** Why the sign-in server cannot register a client for Onyx: it has no
   * registration, or it does not answer. The automatic choice is then off. */
  registrationUnavailable?: "unsupported" | "noAnswer";
  /** The user's own integration: only the creator's own sign-in. */
  personal?: boolean;
  /** A saved integration: the creator connects after the save, not with
   * it. */
  saved?: boolean;
}

/** The server lets only an organization-wide action manager pick Onyx
 * login. A saved Onyx login stays so the form shows it. */
function useAllowedMethods(
  methods: readonly IntegrationAuthMethod[],
  current: IntegrationAuthMethod | null
): readonly IntegrationAuthMethod[] {
  const { isGlobalHolder } = usePermissionAuthority(Permission.MANAGE_ACTIONS);
  return isGlobalHolder || current === "onyx_login"
    ? methods
    : methods.filter((method) => method !== "onyx_login");
}

/** The sign-in card: one radio card for each option that fits the kind,
 * with the fields of the selected option directly under it. */
export default function IntegrationSignInCard(
  props: IntegrationSignInFieldsProps
) {
  const { draft, disabled, showErrors, keyValues } = props;
  const t = useTranslations("admin.integrations.signIn");
  const methods = useAllowedMethods(props.methods, draft.authMethod);
  // The choice that the user made stays while they type: a custom header
  // named "Authorization..." is not the Authorization choice. It holds the
  // headers that the card last sent, so headers from outside the card, such
  // as a new URL check, drop the choice.
  const [chosen, setChosen] = useState<{
    as: SendAs;
    headers: HeaderDraft[];
  } | null>(null);
  const sendAs =
    chosen && sameHeaders(chosen.headers, draft.headers)
      ? chosen.as
      : sendAsOf(draft);
  const selected = signInOptionOf(draft);
  const options = OPTIONS.filter(
    ({ key, method }) =>
      (method === null ? !props.requiresSignIn : methods.includes(method)) &&
      // A personal integration saved with another sign-in keeps showing it.
      (!props.personal || PERSONAL_OPTIONS.includes(key) || key === selected)
  );
  function onChange(next: SignInDraft) {
    setChosen((current) => current && { as: sendAs, headers: next.headers });
    props.onChange(next);
  }
  const copyOf = (option: SignInOption) =>
    props.personal && PERSONAL_OPTIONS.includes(option)
      ? {
          title: t("personalOptionTitle", { option }),
          description: props.saved
            ? t("personalSavedOptionDescription", { option })
            : t("personalOptionDescription", { option }),
        }
      : {
          title: t("optionTitle", { option }),
          description: t("optionDescription", { option }),
        };
  // The key is typed with the add when one key is for everyone, or when the
  // key is the creator's own.
  const keyWithAdd = props.personal
    ? draft.authMode === "individual"
    : draft.authMode === "shared";
  const update = (patch: Partial<SignInDraft>) =>
    onChange({ ...draft, ...patch });

  const apiKeyFields = (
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
            const headers = isSimple(value)
              ? SEND_AS[value]("")
              : draft.headers;
            setChosen({ as: value, headers });
            if (isSimple(value)) props.onChange({ ...draft, headers });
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
      {keyWithAdd &&
        keyValues &&
        keyFieldNames(draft).map((key, index) => (
          <InputVertical
            key={key}
            title={
              key !== "api_key"
                ? key
                : props.personal
                  ? t("personalKeyTitle")
                  : t("keyTitle")
            }
            error={
              showErrors && !keyValues[key]?.trim()
                ? t("keyRequired")
                : index === 0
                  ? props.keyError
                  : undefined
            }
          >
            <InputPasswordTypeIn
              aria-label={
                key !== "api_key"
                  ? key
                  : props.personal
                    ? t("personalKeyTitle")
                    : t("keyTitle")
              }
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
  );

  function fieldsOf(option: SignInOption): ReactNode {
    if (option === "none" || option === "onyx_login") return null;
    const oauth = option === "oauth_individual" || option === "oauth_shared";
    // A catalog app with no OAuth client to enter has no fields.
    if (oauth && props.oauthClient === null) return null;
    // The user signs in; the client details are for the rare service that
    // needs them, so they wait under Advanced unless they are required.
    if (props.personal && oauth && props.oauthClient === undefined)
      return (
        <Section gap={4} alignItems="stretch" height="auto" padding={4}>
          <Collapsible
            title={t("advanced")}
            defaultOpen={draft.providerMode === "manual"}
          >
            <SignInMethodFields {...props} headerTemplate={false} />
          </Collapsible>
        </Section>
      );
    return (
      <Section gap={4} alignItems="stretch" height="auto" padding={4}>
        {option.startsWith("api_") && apiKeyFields}
        {oauth && props.oauthClient !== undefined ? (
          props.oauthClient
        ) : (
          <SignInMethodFields
            {...props}
            onChange={onChange}
            headerTemplate={sendAs === "custom"}
          />
        )}
      </Section>
    );
  }

  const selectedFields = fieldsOf(selected);
  return (
    <Card padding={4}>
      <Section
        gap={2}
        alignItems="stretch"
        height="auto"
        role="radiogroup"
        aria-label={t("method.title")}
      >
        <Content font="main-ui-action" title={t("method.title")} />
        {options.map(({ key: option, method, mode }) => (
          <SelectCard
            key={option}
            padding={3}
            state={option === selected ? "selected" : "empty"}
            disabled={disabled}
            role="radio"
            aria-checked={option === selected}
            aria-label={copyOf(option).title}
            onClick={() =>
              option !== selected &&
              update({ authMethod: method ?? draft.authMethod, authMode: mode })
            }
            expandable
            expanded={option === selected && selectedFields !== null}
            expandableContentHeight="full"
            expandedContent={option === selected ? selectedFields : null}
          >
            <Content
              font="main-ui-action"
              title={copyOf(option).title}
              description={copyOf(option).description}
              badge={
                option === props.detected
                  ? { title: t("detected"), color: "info" }
                  : undefined
              }
            />
          </SelectCard>
        ))}
        {props.footer}
      </Section>
    </Card>
  );
}

/** The header template or the OAuth client of the chosen method. Empty
 * with no sign-in. */
function SignInMethodFields({
  draft,
  onChange,
  shape,
  showErrors,
  disabled,
  headerTemplate,
  registrationUnavailable,
}: IntegrationSignInFieldsProps & { headerTemplate: boolean }) {
  const catalogT = useTranslations("admin.integrations.catalog.steps");
  // Onyx builds the redirect URI from WEB_DOMAIN, the address users open.
  const [origin, setOrigin] = useState("");
  useEffect(() => setOrigin(window.location.origin), []);
  const providerModes = PROVIDER_MODES[shape];
  const t = useTranslations("admin.integrations.signIn");
  const errors = showErrors ? signInErrors(draft) : [];
  const variant = disabled ? "disabled" : "primary";

  function update(patch: Partial<SignInDraft>) {
    onChange({ ...draft, ...patch });
  }

  function updateHeader(index: number, patch: Partial<HeaderDraft>) {
    update({
      headers: draft.headers.map((header, other) =>
        other === index ? { ...header, ...patch } : header
      ),
    });
  }

  function errorFor(
    field: (typeof errors)[number],
    message: string
  ): string | undefined {
    return errors.includes(field) ? message : undefined;
  }

  function urlError(
    field: "authorizationUrl" | "tokenUrl",
    value: string
  ): string | undefined {
    // An http URL shows its error at once: the server never takes it.
    if (normalizedUrl(value) && !isHttpsUrl(value))
      return t("oauth.httpsError");
    return errorFor(field, t("oauth.urlError"));
  }

  return (
    <Section gap={4} alignItems="stretch" height="auto">
      {draft.authMethod === "api_key" && headerTemplate && (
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
                    !name
                      ? errorFor("headerName", t("header.name.error"))
                      : repeated
                        ? errorFor(
                            "headerDuplicate",
                            t("header.name.duplicate")
                          )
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
                          update({
                            headers: draft.headers.filter(
                              (_, other) => other !== index
                            ),
                          })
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
                    last
                      ? errorFor(
                          "headerValue",
                          t("header.value.error", { example: "{api_key}" })
                        )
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
              onClick={() =>
                update({ headers: [...draft.headers, { name: "", value: "" }] })
              }
            >
              {t("header.add")}
            </Button>
          </Section>
        </>
      )}
      {draft.authMethod === "client_credentials" && (
        <Text as="p" font="secondary-body" color="text-03">
          {t("clientCredentials.description")}
        </Text>
      )}
      {draft.authMethod === "oauth2" && providerModes.length > 1 && (
        <InputVertical
          title={t("oauth.providerMode.title")}
          description={
            registrationUnavailable
              ? t(`oauth.providerMode.${registrationUnavailable}`)
              : undefined
          }
        >
          <InputSingleSelect
            placeholder={t("oauth.providerMode.title")}
            value={draft.providerMode}
            defaultOption={providerModes[0]}
            disabled={disabled}
            options={providerModes.map((mode) => ({
              value: mode,
              title: t(`oauth.providerMode.${mode}`),
              disabled: mode === "discovery" && !!registrationUnavailable,
            }))}
            onValueChange={(value) => {
              const mode = providerModes.find((option) => option === value);
              if (mode) update({ providerMode: mode });
            }}
          />
        </InputVertical>
      )}
      {draft.authMethod === "oauth2" && draft.providerMode === "manual" && (
        <CopyField
          label={catalogT("redirectUri")}
          copyLabel={catalogT("copyRedirectUri")}
          value={`${origin}${
            shape === "mcp_server"
              ? "/mcp/oauth/callback"
              : "/oauth-config/callback"
          }`}
        />
      )}
      {draft.authMethod === "oauth2" && draft.providerMode === "manual" && (
        <InputVertical
          title={t("oauth.authorizationUrl")}
          error={urlError("authorizationUrl", draft.authorizationUrl)}
        >
          <InputTypeIn
            aria-label={t("oauth.authorizationUrl")}
            placeholder={t("oauth.urlPlaceholder")}
            value={draft.authorizationUrl}
            variant={variant}
            onChange={(event) =>
              update({ authorizationUrl: event.target.value })
            }
          />
        </InputVertical>
      )}
      {usesClientFields(draft) && (
        <>
          <InputVertical
            title={t("oauth.tokenUrl")}
            error={urlError("tokenUrl", draft.tokenUrl)}
          >
            <InputTypeIn
              aria-label={t("oauth.tokenUrl")}
              placeholder={t("oauth.urlPlaceholder")}
              value={draft.tokenUrl}
              variant={variant}
              onChange={(event) => update({ tokenUrl: event.target.value })}
            />
          </InputVertical>
          <InputVertical
            title={t("oauth.clientId")}
            error={errorFor("clientId", t("oauth.clientIdError"))}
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
            error={errorFor("clientSecret", t("oauth.clientSecretError"))}
          >
            <InputPasswordTypeIn
              aria-label={t("oauth.clientSecret")}
              placeholder={
                draft.hasClientSecret
                  ? t("oauth.clientSecretSaved")
                  : t("oauth.clientSecretPlaceholder")
              }
              value={draft.clientSecret}
              disabled={disabled}
              onChange={(event) => update({ clientSecret: event.target.value })}
            />
          </InputVertical>
          <InputVertical
            title={t("oauth.clientAuthentication.title")}
            description={t("oauth.clientAuthentication.description")}
          >
            <InputSingleSelect
              placeholder={t("oauth.clientAuthentication.title")}
              value={
                draft.tokenEndpointAuthMethod ?? AUTOMATIC_CLIENT_AUTHENTICATION
              }
              defaultOption={AUTOMATIC_CLIENT_AUTHENTICATION}
              disabled={disabled}
              options={CLIENT_AUTHENTICATION_OPTIONS.map(
                ({ value, label }) => ({
                  value,
                  title: t(`oauth.clientAuthentication.${label}`),
                })
              )}
              onValueChange={(value) =>
                update({
                  tokenEndpointAuthMethod:
                    CLIENT_AUTHENTICATION_OPTIONS.find(
                      (option) => option.value === value
                    )?.method ?? null,
                })
              }
            />
          </InputVertical>
        </>
      )}
      {/* A discovery sign-in asks for the scopes that the servers publish. */}
      {usesClientFields(draft) && (
        <InputVertical
          title={t("oauth.scopes.title")}
          description={t("oauth.scopes.description")}
        >
          <InputTypeIn
            aria-label={t("oauth.scopes.title")}
            placeholder={t("oauth.scopes.placeholder")}
            value={draft.scopes}
            variant={variant}
            onChange={(event) => update({ scopes: event.target.value })}
          />
        </InputVertical>
      )}
    </Section>
  );
}
