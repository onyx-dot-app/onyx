"use client";

import { useEffect, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import {
  BasicModalFooter,
  Button,
  Card,
  Collapsible,
  FilePickerButton,
  InputChoice,
  InputSingleSelect,
  InputTypeIn,
  MessageCard,
  Text,
} from "@opal/components";
import {
  Content,
  InputErrorText,
  InputVertical,
  Section,
  toast,
} from "@opal/layouts";
import { IconLoader } from "@opal/loaders";
import { SvgArrowLeft, SvgUploadCloud, SvgX } from "@opal/icons";
import { useNavigation } from "@opal/navigation";
import {
  integrationHref,
  parseNewIntegrationPrefill,
  type NewIntegrationPrefill,
} from "@/lib/customize/paths";
import { FetchError } from "@/lib/fetcher";
import { connectWithOAuth } from "@/lib/integrations/connect";
import { useRefreshIntegrationLists } from "@/lib/integrations/hooks";
import {
  createIntegration,
  startOrganizationOAuth,
} from "@/lib/integrations/svc";
import type {
  AuthMethod,
  EndpointLineError,
  IntegrationAvailability,
  IntegrationConfig,
  IntegrationCreate,
  IntegrationShape,
  McpTransport,
} from "@/lib/integrations/types";
import {
  integrationDetailHref,
  withConnectionTest,
} from "@/lib/integrations/utils";
import {
  isSilentOAuthOutcome,
  opensOAuthInSystemBrowser,
} from "@/lib/oauth/launch";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { capReached } from "@/lib/playground/caps";
import { usePlaygroundCaps } from "@/lib/playground/hooks";
import { Permission } from "@/lib/types";
import { streamMCPServerProbe } from "@/lib/mcp/svc";
import type { MCPSetupProbeResult } from "@/lib/mcp/types";
import {
  detectApi,
  isNotThisKind,
  restBaseUrl,
  SPEC_MAX_SIZE_KB,
  type DetectedApi,
  type SpecFile,
} from "@/sections/integrations/detectApi";
import { integrationLogo } from "@/sections/integrations/integrationLogo";
import IntegrationSignInCard, {
  keyFieldNames,
  signInOptionOf,
  type SignInOption,
} from "@/sections/integrations/IntegrationSignInFields";
import { CreatePage } from "@/sections/customize/CustomizePanel";
import { useListCrumb } from "@/sections/customize/useListCrumb";
import CatalogSuggestion from "@/sections/integrations/CatalogSuggestion";
import UseExistingSuggestion from "@/sections/integrations/UseExistingSuggestion";
import { AudienceCard } from "@/sections/integrations/IntegrationAccessSetting";
import IntegrationNameField from "@/sections/integrations/IntegrationNameField";
import EndpointLine from "@/sections/integrations/EndpointLine";
import OperationPicker from "@/sections/integrations/OperationPicker";
import {
  EndpointLinesField,
  SkippedOperations,
} from "@/sections/integrations/RestEndpointFields";
import {
  DEFAULT_SIGN_IN,
  normalizedUrl,
  SIGN_IN_METHODS,
  signInDraftFromDetected,
  signInErrors,
  signInPayload,
  type SignInDraft,
} from "@/sections/integrations/signIn";

export type AddIntegrationStart =
  | { kind: "mcp_server" }
  | { kind: "api" }
  | { kind: "prefill"; prefill: NewIntegrationPrefill };

/** The start of the add form from its `/new` URL: the prefill of a link, a
 * custom API, or an MCP server. */
export function parseAddIntegrationStart(
  params: Pick<URLSearchParams, "get">
): AddIntegrationStart {
  const prefill = parseNewIntegrationPrefill(params);
  if (prefill) return { kind: "prefill", prefill };
  if (params.get("kind") === "api") return { kind: "api" };
  return { kind: "mcp_server" };
}

type Flow = "mcp_server" | "api";
type Step = "connect" | "detecting" | "setup";
type McpProbe = MCPSetupProbeResult | { kind: "forbidden" };
type Detection = { shape: "mcp_server"; probe: McpProbe } | DetectedApi;
type Audience = "off" | "available";

/** The URL and spec file that a detection checked. */
interface DetectionInputs {
  url: string | null;
  file: SpecFile | null;
}

const TRANSPORTS: readonly McpTransport[] = ["STREAMABLE_HTTP", "SSE"];

/** Sign-in from the probe. The method is set even with no sign-in, so a
 * later choice of sign-in starts from a working method. */
function mcpSignIn(probe: McpProbe): SignInDraft {
  switch (probe.kind) {
    case "oauth":
      return {
        ...DEFAULT_SIGN_IN,
        authMode: "individual",
        authMethod: "oauth2",
        providerMode: probe.discovery.supports_automatic_registration
          ? "discovery"
          : "manual",
        authorizationUrl: probe.discovery.authorization_endpoint ?? "",
        tokenUrl: probe.discovery.token_endpoint ?? "",
      };
    case "auth_unknown":
      return { ...DEFAULT_SIGN_IN, authMode: "shared", authMethod: "api_key" };
    default:
      return {
        ...DEFAULT_SIGN_IN,
        authMethod: "oauth2",
        providerMode: "discovery",
      };
  }
}

/** The name that users see: the spec title, the MCP server name, or the
 * host without a leading `api.`, `mcp.` or `www.`. */
function suggestedName(found: Detection, url: string): string {
  const title =
    found.shape === "mcp_server" && found.probe.kind === "public"
      ? found.probe.server_name
      : found.shape === "openapi"
        ? found.view.title
        : undefined;
  if (title?.trim()) return title.trim();
  return URL.canParse(url)
    ? new URL(url).hostname.replace(/^(api|mcp|www)\./, "")
    : "";
}

interface AddIntegrationFormProps {
  /** Admin adds for the organization; Customize adds the user's own. */
  from: "admin" | "customize";
  start: AddIntegrationStart;
  /** Back to the list. */
  onClose: () => void;
}

/** Adds an integration in two screens, as Claude adds a custom connector:
 * where it is, then one review of what Onyx found with the sign-in and who
 * can use it. Add saves all of it in one request. */
export default function AddIntegrationForm({
  from,
  start,
  onClose,
}: AddIntegrationFormProps) {
  const t = useTranslations("admin.integrations.add");
  const organizationCopy = useTranslations(
    "admin.integrations.detail.configuration.organization"
  );
  const navigation = useNavigation();
  const listCrumb = useListCrumb("integrations");
  const refreshIntegrationLists = useRefreshIntegrationLists();
  const { isGlobalHolder, isScopedManager } = usePermissionAuthority(
    Permission.MANAGE_ACTIONS
  );
  // Customize adds the user's own private integration, for a manager too.
  const own = from === "customize";
  // A manager shares an integration in Admin after the add.
  const canShare = isGlobalHolder || isScopedManager;
  const prefill = start.kind === "prefill" ? start.prefill : null;
  const flow: Flow = start.kind === "prefill" ? "mcp_server" : start.kind;
  const capsT = useTranslations("common.playground.caps");
  const { caps, isLoading: capsLoading } = usePlaygroundCaps();
  // A link can open a kind the menu greys out at its cap.
  const flowAtCap =
    (flow === "mcp_server" && capReached(caps.mcp_servers)) ||
    (flow === "api" && capReached(caps.custom_apis));
  const showAudience = from === "admin" && isGlobalHolder;

  const badPrefillUrl = prefill !== null && !normalizedUrl(prefill.serverUrl);
  const [step, setStep] = useState<Step>(
    prefill && !badPrefillUrl ? "detecting" : "connect"
  );
  const [name, setName] = useState(prefill?.name ?? "");
  // A name that the user typed, or that a link gave, stays on a new check.
  const nameChosen = useRef(prefill !== null);
  const [url, setUrl] = useState(prefill?.serverUrl ?? "");
  const [file, setFile] = useState<SpecFile | null>(null);
  const [readingFile, setReadingFile] = useState(false);
  const [fileError, setFileError] = useState<string | null>(null);
  const [detectError, setDetectError] = useState<string | null>(null);
  // The operations of a spec that gave no actions, shown with the error.
  const [skippedAll, setSkippedAll] = useState<string[]>([]);
  const [detection, setDetection] = useState<Detection | null>(null);
  const [signIn, setSignIn] = useState<SignInDraft>(DEFAULT_SIGN_IN);
  const [keyValues, setKeyValues] = useState<Record<string, string>>({});
  const [audience, setAudience] = useState<Audience>("available");
  const [transport, setTransport] = useState<McpTransport>(
    prefill?.transport ?? "STREAMABLE_HTTP"
  );
  const [endpoints, setEndpoints] = useState("");
  // The base URL of a REST API, or the endpoint of a GraphQL API.
  const [baseUrl, setBaseUrl] = useState("");
  const [operations, setOperations] = useState<ReadonlySet<string>>(new Set());
  const [lineErrors, setLineErrors] = useState<EndpointLineError[]>([]);
  const [showErrors, setShowErrors] = useState(badPrefillUrl);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [detected, setDetected] = useState<SignInOption>();
  // Each detection gets a new run; Back and close drop the run in flight.
  const run = useRef<AbortController | null>(null);
  // Continue with these inputs again returns to the setup step as it was.
  // Null after a failed check, so Continue checks again.
  const detectedFrom = useRef<DetectionInputs | null>(null);
  // The MCP URL that the last check probed. The transport and sign-in come
  // from that check, so an edit of the URL on review checks it again.
  const probedUrl = useRef<string | null>(null);
  // The MCP server that the entered key values are for.
  const keyServer = useRef<string | null>(null);

  // The prefill's server is checked once the caps are known: when the form
  // opens below the MCP cap, or later if the cap clears while it is open.
  const prefillChecked = useRef(false);
  useEffect(() => {
    if (
      prefill &&
      !badPrefillUrl &&
      !capsLoading &&
      !flowAtCap &&
      !prefillChecked.current
    ) {
      prefillChecked.current = true;
      void probeMcp(prefill.serverUrl);
    }
    // Only the caps can change: the prefill is where this form starts.
  }, [capsLoading, flowAtCap]);
  useEffect(() => {
    return () => {
      run.current?.abort();
      // An aborted check did not happen: development's Strict Mode replays
      // the setup after this cleanup, and the replay must check again.
      prefillChecked.current = false;
    };
  }, []);

  const shape: IntegrationShape =
    detection === null
      ? "mcp_server"
      : detection.shape === "rest"
        ? "openapi"
        : detection.shape;
  const methods: readonly AuthMethod[] = SIGN_IN_METHODS[shape];
  const keys = keyFieldNames(signIn);
  const needsKeys =
    signIn.authMode === "shared" && signIn.authMethod === "api_key";

  function newRun(): AbortController {
    run.current?.abort();
    run.current = new AbortController();
    return run.current;
  }

  function enterSetup(
    next: Detection,
    signInDraft: SignInDraft,
    inputs: DetectionInputs | null,
    checkedUrl: string | null
  ) {
    detectedFrom.current = inputs;
    setError(null);
    setDetection(next);
    setSignIn(signInDraft);
    setDetected(signInOptionOf(signInDraft));
    if (!nameChosen.current) setName(suggestedName(next, checkedUrl ?? ""));
    setShowErrors(false);
    setLineErrors([]);
    setStep("setup");
  }

  async function probeMcp(serverUrl: string) {
    const controller = newRun();
    setUrl(serverUrl);
    setStep("detecting");
    probedUrl.current = null;
    let probe: McpProbe;
    try {
      probe = await streamMCPServerProbe(
        serverUrl,
        () => undefined,
        controller.signal
      );
    } catch (failure) {
      if (controller.signal.aborted) return;
      // Only admins can check a server. The add still works.
      probe =
        failure instanceof FetchError && failure.status === 403
          ? { kind: "forbidden" }
          : { kind: "unreachable", reason: "connection_failed" };
    }
    if (controller.signal.aborted) return;
    probedUrl.current = normalizedUrl(serverUrl);
    // The key of another server must not go to this one.
    if (keyServer.current !== probedUrl.current) setKeyValues({});
    keyServer.current = probedUrl.current;
    // A probe with no transport falls back to the default, not to the
    // transport of the server before Back.
    const found =
      probe.kind !== "unreachable" && probe.kind !== "forbidden"
        ? probe.transport
        : null;
    setTransport(
      found ??
        (prefill &&
        normalizedUrl(serverUrl) === normalizedUrl(prefill.serverUrl)
          ? prefill.transport
          : "STREAMABLE_HTTP")
    );
    enterSetup(
      { shape: "mcp_server", probe },
      mcpSignIn(probe),
      probe.kind === "unreachable"
        ? null
        : { url: normalizedUrl(serverUrl), file: null },
      serverUrl
    );
  }

  async function detectCustomApi(apiUrl: string | null) {
    const controller = newRun();
    setStep("detecting");
    setSkippedAll([]);
    let detected: DetectedApi | null;
    try {
      detected = await detectApi(apiUrl, file);
    } catch (error) {
      if (controller.signal.aborted) return;
      // 413: the spec or schema is over the size limit.
      setDetectError(
        isNotThisKind(error) ||
          (error instanceof FetchError && error.status === 413)
          ? t("api.specError", { detail: error.message })
          : t("api.checkFailed")
      );
      setStep("connect");
      return;
    }
    if (controller.signal.aborted) return;
    if (!detected) {
      setDetectError(t("api.url.needed"));
      setStep("connect");
      return;
    }
    if (detected.shape === "openapi" && detected.view.endpoints.length === 0) {
      setDetectError(t("api.noActions"));
      setSkippedAll(detected.view.skipped);
      setStep("connect");
      return;
    }
    if (detected.shape === "openapi") {
      setBaseUrl(detected.view.base_url);
      const keys = detected.view.operation_keys ?? [];
      setOperations(new Set(keys.filter((key) => key.startsWith("GET "))));
    }
    if (detected.shape === "graphql") setBaseUrl(detected.config.endpoint_url);
    // A check again of the same REST API keeps the draft.
    const sameRestApi =
      detected.shape === "rest" &&
      detection?.shape === "rest" &&
      detected.baseUrl === detection.baseUrl;
    if (detected.shape === "rest" && !sameRestApi) {
      setEndpoints("");
      setBaseUrl(detected.baseUrl);
    }
    // The key of another API must not go to this one.
    if (!sameRestApi) setKeyValues({});
    // Most APIs take one key for everyone.
    enterSetup(
      detected,
      sameRestApi
        ? signIn
        : detected.shape === "openapi" && detected.signIn
          ? signInDraftFromDetected(detected.signIn)
          : { ...DEFAULT_SIGN_IN, authMode: "shared", authMethod: "api_key" },
      detected.shape === "rest" && detected.warning !== null
        ? null
        : { url: apiUrl, file },
      apiUrl
    );
  }

  function next() {
    setShowErrors(true);
    setDetectError(null);
    const target = normalizedUrl(url);
    // A bad URL is not a blank one: never reuse a setup from no URL.
    if (url.trim() && !target) return;
    const last = detectedFrom.current;
    if (last && last.url === target && last.file === file) {
      setShowErrors(false);
      setStep("setup");
      return;
    }
    if (flow === "mcp_server") {
      if (target) void probeMcp(target);
      return;
    }
    if (!target && !file) return;
    void detectCustomApi(target);
  }

  function back() {
    run.current?.abort();
    setStep("connect");
  }

  function config(): IntegrationConfig | null {
    switch (detection?.shape) {
      case undefined:
        return null;
      case "mcp_server": {
        const serverUrl = normalizedUrl(url);
        return serverUrl
          ? { shape: "mcp_server", server_url: serverUrl, transport }
          : null;
      }
      case "openapi": {
        const base = restBaseUrl(baseUrl);
        if (!base) return null;
        if (detection.needsPicker && operations.size === 0) return null;
        return {
          shape: "openapi",
          openapi_document: detection.view.openapi_document,
          base_url: base,
          endpoints: detection.view.endpoints,
          operations: detection.needsPicker ? [...operations] : null,
        };
      }
      case "rest": {
        const base = restBaseUrl(baseUrl);
        const lines = endpoints.split("\n");
        if (!base || !lines.some((line) => line.trim())) return null;
        return {
          shape: "openapi",
          openapi_document: null,
          base_url: base,
          endpoints: lines,
        };
      }
      case "graphql": {
        const endpoint = normalizedUrl(baseUrl);
        return endpoint
          ? { ...detection.config, endpoint_url: endpoint }
          : null;
      }
    }
  }

  async function add() {
    setError(null);
    const serverUrl = normalizedUrl(url);
    if (
      detection?.shape === "mcp_server" &&
      serverUrl &&
      serverUrl !== probedUrl.current
    ) {
      void probeMcp(serverUrl);
      return;
    }
    const body = config();
    const missingKey = needsKeys && keys.some((key) => !keyValues[key]?.trim());
    if (
      !name.trim() ||
      !body ||
      signInErrors(signIn).length > 0 ||
      missingKey
    ) {
      setShowErrors(true);
      return;
    }
    // One account for everyone: Add goes on to the vendor's consent, in a
    // tab that opens in the click, before the awaits.
    const consent =
      from === "admin" &&
      !prefill?.returnTo &&
      signIn.authMode === "shared" &&
      signIn.authMethod === "oauth2";
    const popup =
      consent && !opensOAuthInSystemBrowser()
        ? window.open("about:blank", "_blank")
        : null;
    setBusy(true);
    setLineErrors([]);
    try {
      const request: IntegrationCreate = {
        name: name.trim(),
        description:
          detection?.shape === "openapi"
            ? (detection.view.description ?? null)
            : null,
        ...signInPayload(signIn),
        config: body,
        state: showAudience ? audience : undefined,
        organization_fields: needsKeys
          ? Object.fromEntries(keys.map((key) => [key, keyValues[key] ?? ""]))
          : null,
      };
      const created = await createIntegration(request, own);
      toast.success(t("created", { name: created.name }));
      await refreshIntegrationLists();
      // Replace the add page, so Back does not open it again.
      if (prefill?.returnTo || from !== "admin") {
        navigation.go(prefill?.returnTo ?? integrationHref(created.id), {
          replace: true,
        });
        return;
      }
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
      if (error instanceof FetchError)
        setLineErrors(error.info?.line_errors ?? []);
      setError(error instanceof Error ? error.message : t("createFailed"));
      setBusy(false);
    }
  }

  function probeSummary(probe: McpProbe): string {
    switch (probe.kind) {
      case "public":
        return t("mcp.probe.public", { count: probe.tool_count });
      case "oauth":
        return t("mcp.probe.oauth");
      case "auth_unknown":
        return t("mcp.probe.authUnknown");
      case "unreachable":
        return t("mcp.probe.unreachable");
      case "forbidden":
        return t("mcp.probe.forbidden");
    }
  }

  // The review step names what it adds, as a confirm step does.
  const title =
    prefill || (step === "setup" && name.trim())
      ? t("modal.namedTitle", { name: name.trim() || (prefill?.name ?? "") })
      : t(`modal.${flow}.title`);

  function connectStep() {
    const apiUrl = normalizedUrl(url);
    const urlKey = flow === "mcp_server" ? "mcp.url" : "api.url";
    const urlError =
      flow === "mcp_server"
        ? showErrors && !apiUrl
          ? t("mcp.url.error")
          : undefined
        : (detectError ??
          (showErrors && (url.trim() ? !apiUrl : !file)
            ? t("api.url.error")
            : undefined));
    return (
      <Section gap={4} alignItems="stretch" height="auto">
        <InputVertical
          title={t(`${urlKey}.title`)}
          description={
            flow === "mcp_server" ? undefined : t("api.url.description")
          }
          error={urlError}
        >
          <InputTypeIn
            aria-label={t(`${urlKey}.title`)}
            placeholder={t(`${urlKey}.placeholder`)}
            value={url}
            onChange={(event) => {
              setUrl(event.target.value);
              setDetectError(null);
            }}
          />
        </InputVertical>
        {flow === "api" && (
          <Section
            flexDirection="row"
            justifyContent="start"
            alignItems="center"
            gap={1}
            height="auto"
          >
            {file && (
              <Text font="secondary-body" color="text-03">
                {t("api.upload.chosen", { file: file.name })}
              </Text>
            )}
            {!file && (
              <FilePickerButton
                size="sm"
                prominence="tertiary"
                icon={SvgUploadCloud}
                multiple={false}
                disabled={readingFile}
                inputLabel={t("api.upload.label")}
                onFiles={(files) => {
                  const picked = files[0];
                  if (!picked) return;
                  if (picked.size > SPEC_MAX_SIZE_KB * 1024) {
                    setFileError(t("api.tooLarge"));
                    return;
                  }
                  setReadingFile(true);
                  setFileError(null);
                  picked
                    .text()
                    .then((text) => {
                      if (!text.trim()) {
                        setFileError(t("api.failed"));
                        return;
                      }
                      setFile({ name: picked.name, text });
                      setDetectError(null);
                    })
                    .catch(() => setFileError(t("api.failed")))
                    .finally(() => setReadingFile(false));
                }}
              >
                {t("api.upload.label")}
              </FilePickerButton>
            )}
            {(file || fileError) && (
              <Button
                size="sm"
                prominence="tertiary"
                icon={SvgX}
                aria-label={t("api.upload.remove")}
                onClick={() => {
                  setFile(null);
                  setFileError(null);
                  setDetectError(null);
                }}
              />
            )}
          </Section>
        )}
        {flow === "api" && fileError && (
          <InputErrorText type="error">{fileError}</InputErrorText>
        )}
        {detectError !== null && <SkippedOperations lines={skippedAll} />}
      </Section>
    );
  }

  function summary(found: Detection): string {
    switch (found.shape) {
      case "mcp_server":
        return probeSummary(found.probe);
      case "openapi":
        return t("detected.openapi", { count: found.view.endpoints.length });
      case "rest":
        if (found.warning === null) return t("detected.rest");
        return found.warning.reason === "tooLarge"
          ? t("detected.restTooLarge", { detail: found.warning.detail })
          : t("detected.restUnreachable", { detail: found.warning.detail });
      case "graphql":
        return t("detected.graphql", {
          queries: found.queries,
          mutations: found.mutations,
        });
    }
  }

  function foundCard(found: Detection) {
    const problem =
      (found.shape === "mcp_server" &&
        (found.probe.kind === "unreachable" ||
          found.probe.kind === "forbidden")) ||
      (found.shape === "rest" && found.warning !== null);
    const [urlTitle, urlError, valid] =
      found.shape === "mcp_server"
        ? [t("mcp.url.title"), t("mcp.url.error"), normalizedUrl(url)]
        : found.shape === "graphql"
          ? [
              t("graphql.endpointUrl.title"),
              t("graphql.endpointUrl.required"),
              normalizedUrl(baseUrl),
            ]
          : [
              t("rest.baseUrl.title"),
              t("rest.baseUrl.required"),
              restBaseUrl(baseUrl),
            ];
    return (
      <Card padding={4}>
        <Section gap={4} alignItems="stretch" height="auto">
          <Content
            font="main-ui-action"
            title={t("foundTitle")}
            description={
              problem || found.shape === "openapi" ? undefined : summary(found)
            }
          />
          {problem && <MessageCard variant="warning" title={summary(found)} />}
          <InputVertical
            title={urlTitle}
            error={showErrors && !valid ? urlError : undefined}
          >
            <InputTypeIn
              aria-label={urlTitle}
              value={found.shape === "mcp_server" ? url : baseUrl}
              variant={busy ? "disabled" : "primary"}
              onChange={(event) => {
                const value = event.target.value;
                if (found.shape === "mcp_server") return setUrl(value);
                // The key of one API must not go to another.
                if (normalizedUrl(value) !== normalizedUrl(baseUrl))
                  setKeyValues({});
                setBaseUrl(value);
              }}
            />
          </InputVertical>
          {found.shape === "openapi" && found.needsPicker && (
            <Section gap={1} alignItems="stretch" height="auto">
              <OperationPicker
                lines={found.view.endpoints}
                keys={found.view.operation_keys ?? []}
                selected={operations}
                onSelectedChange={setOperations}
                busy={busy}
              />
              {showErrors && operations.size === 0 && (
                <InputErrorText type="error">
                  {t("rest.endpoints.selectRequired")}
                </InputErrorText>
              )}
            </Section>
          )}
          {found.shape === "openapi" && !found.needsPicker && (
            <Collapsible
              defaultOpen={false}
              title={t("detected.openapi", {
                count: found.view.endpoints.length,
              })}
            >
              <Section gap={2} alignItems="stretch" height="auto">
                {found.view.endpoints.map((line) => (
                  <EndpointLine key={line} line={line} />
                ))}
              </Section>
            </Collapsible>
          )}
          {found.shape === "openapi" && (
            <SkippedOperations lines={found.view.skipped} />
          )}
          {found.shape === "rest" && (
            <EndpointLinesField
              value={endpoints}
              onChange={(value) => {
                setEndpoints(value);
                setLineErrors([]);
              }}
              lineErrors={lineErrors}
              showErrors={showErrors}
              disabled={busy}
            />
          )}
        </Section>
      </Card>
    );
  }

  function setupStep(found: Detection) {
    const Logo = integrationLogo({
      name,
      shape,
      server_url: found.shape === "mcp_server" ? url : baseUrl,
    });
    return (
      <Section gap={4} alignItems="stretch" height="auto">
        <Card padding={4}>
          <IntegrationNameField
            icon={Logo}
            value={name}
            onChange={(value) => {
              nameChosen.current = true;
              setName(value);
            }}
            showErrors={showErrors}
            disabled={busy}
          />
        </Card>
        {foundCard(found)}
        <IntegrationSignInCard
          draft={signIn}
          onChange={(draft) => {
            setSignIn(draft);
            setError(null);
          }}
          methods={methods}
          shape={shape}
          showErrors={showErrors}
          disabled={busy}
          keyValues={keyValues}
          detected={
            found.shape === "mcp_server" ||
            (found.shape === "openapi" && found.signIn)
              ? detected
              : undefined
          }
          onKeyValuesChange={(values) => {
            setKeyValues(values);
            setError(null);
          }}
          noOrganizationOAuth={own}
        />
        {showAudience && (
          <AudienceCard
            value={audience}
            onChange={setAudience}
            disabled={busy}
          />
        )}
        {found.shape === "mcp_server" && (
          <Card padding={4}>
            <Collapsible defaultOpen={false} title={t("advanced")}>
              <InputVertical title={t("mcp.transport.title")}>
                <InputSingleSelect
                  placeholder={t("mcp.transport.title")}
                  value={transport}
                  defaultOption="STREAMABLE_HTTP"
                  disabled={busy}
                  options={TRANSPORTS.map((value) => ({
                    value,
                    title:
                      value === "SSE"
                        ? t("mcp.transport.sse")
                        : t("mcp.transport.streamableHttp"),
                  }))}
                  onValueChange={(value) => {
                    const picked = TRANSPORTS.find(
                      (option) => option === value
                    );
                    if (picked) setTransport(picked);
                  }}
                />
              </InputVertical>
            </Collapsible>
          </Card>
        )}
      </Section>
    );
  }

  const backButton = (
    <Button
      prominence="secondary"
      disabled={busy}
      icon={step === "connect" ? undefined : SvgArrowLeft}
      onClick={step === "connect" ? onClose : back}
    >
      {step === "connect" ? t("cancel") : t("back")}
    </Button>
  );

  const description =
    step !== "setup"
      ? t(`modal.${flow}.description`)
      : own
        ? t("personal", { share: canShare ? "yes" : "no" })
        : undefined;
  const body = flowAtCap ? (
    <MessageCard
      variant="warning"
      title={capsT("title")}
      description={capsT(
        flow === "mcp_server" ? "mcpServersTooltip" : "customApisTooltip"
      )}
    />
  ) : (
    <>
      {prefill && normalizedUrl(url) === normalizedUrl(prefill.serverUrl) && (
        <UseExistingSuggestion
          serverName={prefill.name}
          serverUrl={prefill.serverUrl}
          onLinked={() =>
            prefill.returnTo ? navigation.go(prefill.returnTo) : onClose()
          }
        />
      )}
      {step === "connect" && connectStep()}
      {step === "detecting" && (
        <Section
          flexDirection="row"
          justifyContent="start"
          alignItems="center"
          gap={2}
          height="auto"
        >
          <IconLoader size={16} />
          <Text font="secondary-body" color="text-03">
            {t("detecting")}
          </Text>
        </Section>
      )}
      {step === "setup" && flow === "mcp_server" && (
        <CatalogSuggestion serverUrl={url} />
      )}
      {step === "setup" && detection && setupStep(detection)}
      {error && (
        <Section role="alert" height="auto" alignItems="start">
          <Text as="p" font="secondary-body" color="status-error-05">
            {error}
          </Text>
        </Section>
      )}
    </>
  );
  const footer = flowAtCap ? (
    <BasicModalFooter
      cancel={
        <Button prominence="secondary" onClick={onClose}>
          {t("cancel")}
        </Button>
      }
    />
  ) : (
    <BasicModalFooter
      cancel={backButton}
      submit={
        step === "setup" ? (
          <Button disabled={busy} onClick={() => void add()}>
            {busy ? t("adding") : t("submit")}
          </Button>
        ) : (
          <Button
            disabled={
              step === "detecting" ||
              readingFile ||
              (flow === "api" && fileError !== null)
            }
            onClick={next}
          >
            {t("continue")}
          </Button>
        )
      }
    />
  );
  return (
    <CreatePage
      trail={[listCrumb]}
      canLeave={() => !busy}
      parts={{ title, description, body, footer }}
    />
  );
}
