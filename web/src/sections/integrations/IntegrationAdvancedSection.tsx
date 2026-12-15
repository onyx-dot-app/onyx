"use client";

import type { Ref } from "react";
import { useTranslations } from "next-intl";
import { Collapsible, InputSingleSelect, InputTypeIn } from "@opal/components";
import { InputVertical, Section } from "@opal/layouts";
import type {
  McpTransport,
  OAuthTokenEndpointAuthMethod,
} from "@/lib/integrations/types";
import IntegrationSection, {
  type IntegrationSectionSave,
} from "@/sections/integrations/IntegrationSection";
import {
  DEFAULT_SIGN_IN,
  intentOf,
  usesClientFields,
  type SignInDraft,
} from "@/sections/integrations/signIn";

const TRANSPORTS: readonly McpTransport[] = ["STREAMABLE_HTTP", "SSE"];

const CLIENT_AUTHENTICATION_OPTIONS = [
  { value: "client_secret_post", label: "body" },
  { value: "client_secret_basic", label: "basic" },
] as const satisfies readonly {
  value: OAuthTokenEndpointAuthMethod;
  label: string;
}[];

/** The transport of a stored server. An integration server is remote, so a
 * stored STDIO transport reads as the default. */
export function remoteTransport(transport: string): McpTransport {
  return transport === "SSE" ? "SSE" : "STREAMABLE_HTTP";
}

interface AdvancedFields {
  /** The endpoints of a registered client, which the server published. */
  endpoints: boolean;
  /** An entered client sets its own client authentication; an own client at
   * the server's endpoints reads it from the server. */
  clientAuthentication: "entered" | "server" | null;
  scopes: boolean;
}

/** The sign-in fields that the Advanced section holds for a sign-in, or null
 * when the section has nothing to show with the transport. A client at the
 * server's endpoints asks for the scopes that the server publishes, so only
 * a client with entered endpoints, or machine to machine, has scopes. */
export function advancedFields(
  signIn: SignInDraft | null,
  transport: McpTransport | null
): AdvancedFields | null {
  const intent = signIn ? intentOf(signIn) : null;
  const oauth = intent?.method === "oauth";
  const entered = !!signIn && oauth && usesClientFields(signIn);
  const own = oauth && intent?.client === "own";
  const endpoints =
    !!signIn &&
    oauth &&
    intent?.client === "discovery" &&
    (signIn.authorizationUrl !== "" || signIn.tokenUrl !== "");
  const fields: AdvancedFields = {
    endpoints,
    clientAuthentication: entered ? "entered" : own ? "server" : null,
    scopes: entered,
  };
  return fields.endpoints ||
    fields.clientAuthentication !== null ||
    fields.scopes ||
    transport !== null
    ? fields
    : null;
}

interface IntegrationAdvancedSectionProps {
  /** The sign-in that the section's fields belong to; null with no Sign-in
   * section. */
  signIn: SignInDraft | null;
  onSignInChange: (draft: SignInDraft) => void;
  /** The transport of a custom MCP server; null for any other integration. */
  transport: McpTransport | null;
  onTransportChange?: (transport: McpTransport) => void;
  /** How the server's metadata says a client authenticates, if known. */
  serverAuthentication: OAuthTokenEndpointAuthMethod | null;
  disabled: boolean;
  /** Shown under the transport, such as what a saved change does. */
  transportNote?: string;
  /** The section's Cancel and Save. */
  save?: IntegrationSectionSave;
  ref?: Ref<HTMLDivElement>;
}

/** The settings that most integrations keep as they are, in one fold at the
 * end of create and of Configuration: the OAuth client's scopes, client
 * authentication and endpoints, and the MCP transport. */
export default function IntegrationAdvancedSection({
  signIn,
  onSignInChange,
  transport,
  onTransportChange,
  serverAuthentication,
  disabled,
  transportNote,
  save,
  ref,
}: IntegrationAdvancedSectionProps) {
  const t = useTranslations("admin.integrations.add");
  const signInCopy = useTranslations("admin.integrations.signIn");
  const fields = advancedFields(signIn, transport);
  if (!fields) return null;
  const variant = disabled ? "disabled" : "primary";
  const update = (patch: Partial<SignInDraft>) =>
    signIn && onSignInChange({ ...signIn, ...patch });

  return (
    <IntegrationSection ref={ref} title={t("advanced")} save={save}>
      <Collapsible
        defaultOpen={false}
        font="main-ui-action"
        title={t("advanced")}
      >
        <Section gap={4} alignItems="stretch" height="auto">
          {signIn &&
            fields.endpoints &&
            (["authorizationUrl", "tokenUrl"] as const).map(
              (field) =>
                signIn[field] && (
                  <InputVertical
                    key={field}
                    title={signInCopy(`oauth.${field}`)}
                  >
                    <InputTypeIn
                      aria-label={signInCopy(`oauth.${field}`)}
                      value={signIn[field]}
                      variant="readOnly"
                    />
                  </InputVertical>
                )
            )}
          {signIn && fields.scopes && (
            <InputVertical
              title={signInCopy("oauth.scopes.title")}
              description={signInCopy("oauth.scopes.description")}
            >
              <InputTypeIn
                aria-label={signInCopy("oauth.scopes.title")}
                placeholder={signInCopy("oauth.scopes.placeholder")}
                value={signIn.scopes}
                variant={variant}
                onChange={(event) => update({ scopes: event.target.value })}
              />
            </InputVertical>
          )}
          {signIn && fields.clientAuthentication && (
            <InputVertical
              title={signInCopy("oauth.clientAuthentication.title")}
              description={
                fields.clientAuthentication === "entered"
                  ? signInCopy("oauth.clientAuthentication.description")
                  : undefined
              }
            >
              {fields.clientAuthentication === "entered" ? (
                <InputSingleSelect
                  placeholder={signInCopy("oauth.clientAuthentication.title")}
                  value={signIn.tokenEndpointAuthMethod}
                  defaultOption={DEFAULT_SIGN_IN.tokenEndpointAuthMethod}
                  disabled={disabled}
                  options={CLIENT_AUTHENTICATION_OPTIONS.map(
                    ({ value, label }) => ({
                      value,
                      title: signInCopy(`oauth.clientAuthentication.${label}`),
                    })
                  )}
                  onValueChange={(value) => {
                    const method = CLIENT_AUTHENTICATION_OPTIONS.find(
                      (option) => option.value === value
                    )?.value;
                    if (method) update({ tokenEndpointAuthMethod: method });
                  }}
                />
              ) : (
                <InputTypeIn
                  aria-label={signInCopy("oauth.clientAuthentication.title")}
                  value={signInCopy("oauth.clientAuthentication.fromServer", {
                    method: serverAuthentication ?? "other",
                  })}
                  variant="readOnly"
                />
              )}
            </InputVertical>
          )}
          {transport !== null && (
            <InputVertical
              title={t("mcp.transport.title")}
              subDescription={transportNote}
            >
              <InputSingleSelect
                placeholder={t("mcp.transport.title")}
                value={transport}
                defaultOption="STREAMABLE_HTTP"
                disabled={disabled}
                options={TRANSPORTS.map((option) => ({
                  value: option,
                  title:
                    option === "SSE"
                      ? t("mcp.transport.sse")
                      : t("mcp.transport.streamableHttp"),
                }))}
                onValueChange={(picked) => {
                  const next = TRANSPORTS.find((option) => option === picked);
                  if (next) onTransportChange?.(next);
                }}
              />
            </InputVertical>
          )}
        </Section>
      </Collapsible>
    </IntegrationSection>
  );
}
