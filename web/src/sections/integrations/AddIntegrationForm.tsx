"use client";

import { useEffect, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import {
  BasicModalFooter,
  Button,
  Card,
  Collapsible,
  FilePickerButton,
  InputSingleSelect,
  InputSingleUpload,
  InputTextArea,
  InputTypeIn,
  MessageCard,
  ReadOnlyRegion,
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
import { SvgUploadCloud, SvgX } from "@opal/icons";
import { useNavigation } from "@opal/navigation";
import {
  integrationHref,
  parseNewIntegrationPrefill,
  type NewIntegrationPrefill,
} from "@/lib/customize/paths";
import {
  FetchError,
  fetchErrorDetail,
  isCredentialRefusal,
} from "@/lib/fetcher";
import { connectWithOAuth } from "@/lib/integrations/connect";
import {
  useRefreshIntegrationLists,
  useSignInToOwnIntegration,
} from "@/lib/integrations/hooks";
import {
  createIntegration,
  introspectGraphQL,
  startOrganizationOAuth,
} from "@/lib/integrations/svc";
import type {
  IntegrationAuthMethod,
  IntegrationAvailability,
  EndpointLineError,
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
  oauthFailureMessage,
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
  graphqlResult,
  isNotThisKind,
  restBaseUrl,
  serverVariable,
  SPEC_MAX_SIZE_KB,
  specTextTooLarge,
  type DetectedApi,
  type SpecFile,
} from "@/sections/integrations/detectApi";
import { integrationLogo } from "@/sections/integrations/integrationLogo";
import IntegrationSignInCard, {
  keyFieldNames,
  personalSignIn,
  signInOptionOf,
  type SignInOption,
} from "@/sections/integrations/IntegrationSignInFields";
import { CreatePage } from "@/sections/customize/CustomizePanel";
import { useListCrumb } from "@/sections/customize/useListCrumb";
import CatalogSuggestion from "@/sections/integrations/CatalogSuggestion";
import UseExistingSuggestion from "@/sections/integrations/UseExistingSuggestion";
import IntegrationAccessFields, {
  availabilityAfterAdd,
} from "@/sections/integrations/IntegrationAccessFields";
import IntegrationSection from "@/sections/integrations/IntegrationSection";
import IntegrationNameField from "@/sections/integrations/IntegrationNameField";
import EndpointLine from "@/sections/integrations/EndpointLine";
import OperationPicker from "@/sections/integrations/OperationPicker";
import {
  EndpointLinesField,
  SkippedOperations,
} from "@/sections/integrations/RestEndpointFields";
import {
  DEFAULT_SIGN_IN,
  httpsOrBlank,
  normalizedUrl,
  SIGN_IN_METHODS,
  signInDraftFromDetected,
  signInErrors,
  signInPayload,
  type SignInDraft,
} from "@/sections/integrations/signIn";
import {
  usePlaygroundRefusalToast,
  useSalesHandoff,
} from "@/lib/playground-sales/hooks";
import { salesHandoffParts } from "@/lib/playground-sales/utils";
import SalesActionButton from "@/sections/playground-sales/SalesActionButton";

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
type Detection = { shape: "mcp_server"; probe: ReachedProbe } | DetectedApi;

/** The URL and spec file that a detection checked. */
interface DetectionInputs {
  url: string | null;
  file: SpecFile | null;
}

const TRANSPORTS: readonly McpTransport[] = ["STREAMABLE_HTTP", "SSE"];
/** A probe that reached the server. An unreachable one stays on the URL. */
type ReachedProbe = Exclude<McpProbe, { kind: "unreachable" }>;

/** The probe's summary key: OAuth whose sign-in server did not answer has
 * its own. */
function probeKey(
  probe: Exclude<ReachedProbe, { kind: "public" }>
): "oauth" | "oauthNoAnswer" | "authUnknown" | "forbidden" {
  switch (probe.kind) {
    case "oauth":
      return probe.discovery.status === "metadata_found"
        ? "oauth"
        : "oauthNoAnswer";
    case "auth_unknown":
      return "authUnknown";
    case "forbidden":
      return "forbidden";
  }
}

/** The sign-in option that the probe found. A guess, or a probe that found
 * no answer, marks none. */
export function mcpDetected(probe: ReachedProbe): SignInOption | undefined {
  if (probe.kind === "public") return "none";
  if (probe.kind === "oauth" && probe.discovery.status === "metadata_found")
    return "oauth_individual";
  return undefined;
}

/** Why Onyx cannot register its own client at the sign-in server. */
export function mcpRegistrationUnavailable(
  probe: ReachedProbe
): "unsupported" | "noAnswer" | undefined {
  if (probe.kind !== "oauth") return undefined;
  if (probe.discovery.status !== "metadata_found") return "noAnswer";
  return probe.discovery.supports_automatic_registration === false
    ? "unsupported"
    : undefined;
}

/** Sign-in from the probe. The method is set even with no sign-in, so a
 * later choice of sign-in starts from a working method. */
export function mcpSignIn(probe: ReachedProbe): SignInDraft {
  switch (probe.kind) {
    case "oauth": {
      const { discovery } = probe;
      return {
        ...DEFAULT_SIGN_IN,
        authMode: "individual",
        authMethod: "oauth2",
        providerMode: discovery.supports_automatic_registration
          ? "discovery"
          : "manual",
        authorizationUrl: httpsOrBlank(discovery.authorization_endpoint),
        tokenUrl: httpsOrBlank(discovery.token_endpoint),
        tokenEndpointAuthMethod:
          discovery.token_endpoint_auth_method ??
          DEFAULT_SIGN_IN.tokenEndpointAuthMethod,
      };
    }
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
  const showRefusal = usePlaygroundRefusalToast();
  const organizationCopy = useTranslations(
    "admin.integrations.detail.configuration.organization"
  );
  const signInCopy = useTranslations("admin.integrations.signIn");
  const accessCopy = useTranslations("admin.integrations.access");
  const navigation = useNavigation();
  const listCrumb = useListCrumb("integrations");
  const refreshIntegrationLists = useRefreshIntegrationLists();
  const signInToOwn = useSignInToOwnIntegration();
  const { isGlobalHolder, isScopedManager } = usePermissionAuthority(
    Permission.MANAGE_ACTIONS
  );
  // Customize adds the user's own private integration, for a manager too.
  const own = from === "customize";
  // A manager shares an integration in Admin after the add.
  const canShare = isGlobalHolder || isScopedManager;
  const { isGlobalHolder: canCreate } = usePermissionAuthority(
    Permission.CREATE_INTEGRATIONS
  );
  const canAdd = own ? canCreate : canShare;
  const prefill = start.kind === "prefill" ? start.prefill : null;
  const flow: Flow = start.kind === "prefill" ? "mcp_server" : start.kind;
  const capsT = useTranslations("common.playground.caps");
  const capHandoff = useSalesHandoff("caps-notice");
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
  const [integrationDescription, setIntegrationDescription] = useState("");
  // A name that the user typed, or that a link gave, stays on a new check.
  const nameChosen = useRef(prefill !== null);
  // A description that the user typed stays on a new check.
  const descriptionChosen = useRef(false);
  const [url, setUrl] = useState(prefill?.serverUrl ?? "");
  const [file, setFile] = useState<SpecFile | null>(null);
  const [readingFile, setReadingFile] = useState(false);
  // A schema file that is still being read: Add would save the old schema.
  const [readingSchema, setReadingSchema] = useState(false);
  const [fileError, setFileError] = useState<string | null>(null);
  const [detectError, setDetectError] = useState<string | null>(null);
  // A URL that answered 404 or that Onyx cannot reach: the user fixes it, or
  // adds endpoints by hand.
  const [byHand, setByHand] = useState<DetectedApi | null>(null);
  // A schema upload over the size limit, for a GraphQL API that needs a key.
  const [schemaTooLarge, setSchemaTooLarge] = useState(false);
  // The operations of a spec that gave no actions, shown with the error.
  const [skippedAll, setSkippedAll] = useState<string[]>([]);
  const [detection, setDetection] = useState<Detection | null>(null);
  const [signIn, setSignIn] = useState<SignInDraft>(DEFAULT_SIGN_IN);
  const [keyValues, setKeyValues] = useState<Record<string, string>>({});
  const [audience, setAudience] =
    useState<IntegrationAvailability>("available");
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
  const [keyRefused, setKeyRefused] = useState(false);
  const [detected, setDetected] = useState<SignInOption>();
  const [registrationUnavailable, setRegistrationUnavailable] = useState<
    "unsupported" | "noAnswer" | undefined
  >();
  // Each detection gets a new run; Back and close drop the run in flight.
  const run = useRef<AbortController | null>(null);
  // Continue with these inputs again returns to the setup step as it was.
  // Null after a failed check, so Continue checks again.
  const detectedFrom = useRef<DetectionInputs | null>(null);
  // The MCP URL that the entered key is for.
  const [keyUrl, setKeyUrl] = useState<string | null>(null);

  /** The key and its refusal are for one server or API only. */
  function clearKey() {
    setKeyValues({});
    setKeyRefused(false);
  }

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
      ? flow === "api"
        ? "openapi"
        : "mcp_server"
      : detection.shape === "rest"
        ? "openapi"
        : detection.shape;
  const methods: readonly IntegrationAuthMethod[] = SIGN_IN_METHODS[shape];
  const keys = keyFieldNames(signIn);
  // The key is typed with the add: one key for everyone in Admin, the
  // user's own key in Customize.
  const needsKeys =
    signIn.authMethod === "api_key" &&
    signIn.authMode === (own ? "individual" : "shared");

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
    const draft = own ? personalSignIn(signInDraft) : signInDraft;
    setSignIn(draft);
    setDetected(
      next.shape === "mcp_server"
        ? mcpDetected(next.probe)
        : signInOptionOf(draft)
    );
    setRegistrationUnavailable(
      next.shape === "mcp_server"
        ? mcpRegistrationUnavailable(next.probe)
        : undefined
    );
    if (!nameChosen.current) setName(suggestedName(next, checkedUrl ?? ""));
    if (!descriptionChosen.current)
      setIntegrationDescription(
        next.shape === "openapi" ? (next.view.description ?? "") : ""
      );
    setShowErrors(false);
    setLineErrors([]);
    setStep("setup");
  }

  async function probeMcp(serverUrl: string) {
    const controller = newRun();
    setUrl(serverUrl);
    setStep("detecting");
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
    // Nothing to set up at a server that Onyx cannot reach: the user fixes
    // the URL.
    if (probe.kind === "unreachable") {
      detectedFrom.current = null;
      setDetection(null);
      setDetectError(t("mcp.probe.unreachable"));
      setStep("connect");
      return;
    }
    // The key of another server must not go to this one.
    if (keyUrl !== normalizedUrl(serverUrl)) clearKey();
    // A probe with no transport falls back to the default, not to the
    // transport of the server checked before.
    const found = probe.kind !== "forbidden" ? probe.transport : null;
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
      { url: normalizedUrl(serverUrl), file: null },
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
    const stop =
      detected.shape === "rest" ? detected.warning?.reason : undefined;
    if (stop === "notFound" || stop === "unreachable") {
      setDetectError(
        t(stop === "notFound" ? "detected.notFound" : "detected.unreachable")
      );
      setByHand(detected);
      setStep("connect");
      return;
    }
    applyDetected(detected, apiUrl);
  }

  function applyDetected(detected: DetectedApi, apiUrl: string | null) {
    setByHand(null);
    setSchemaTooLarge(false);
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
      detected.baseUrl !== "" &&
      detected.baseUrl === detection.baseUrl;
    if (detected.shape === "rest" && !sameRestApi) {
      setEndpoints("");
      setBaseUrl(detected.baseUrl);
    }
    // The key of another API must not go to this one.
    if (!sameRestApi) clearKey();
    // A GraphQL API that refused introspection needs a key. Otherwise, with
    // no sign-in in the spec, Onyx reached the API with no credential or
    // found no sign-in to ask for, so the API starts with no sign-in.
    enterSetup(
      detected,
      sameRestApi
        ? signIn
        : detected.shape === "openapi" && detected.view.detected_sign_in
          ? signInDraftFromDetected(detected.view.detected_sign_in)
          : detected.shape === "graphql" && detected.needsKey
            ? { ...DEFAULT_SIGN_IN, authMode: "shared", authMethod: "api_key" }
            : DEFAULT_SIGN_IN,
      // Continue checks again a URL that did not answer as it should.
      (detected.shape === "rest" && detected.warning !== null) ||
        (detected.shape === "graphql" && detected.apiError !== null)
        ? null
        : { url: apiUrl, file },
      apiUrl
    );
  }

  /** Try again of a GraphQL error checks the endpoint as it is now. */
  function detectAgain() {
    const endpoint =
      detection?.shape === "graphql" ? normalizedUrl(baseUrl) : null;
    void detectCustomApi(endpoint || normalizedUrl(url));
  }

  /** Goes on with a URL that answered 404 or that Onyx cannot reach, as a
   * REST API with no spec. */
  function addEndpointsByHand() {
    if (!byHand) return;
    setDetectError(null);
    applyDetected(byHand, normalizedUrl(url));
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

  /** An edit of the URL or the spec locks the setup until Continue checks
   * the new input. */
  function editInput() {
    setDetectError(null);
    if (step === "connect") return;
    run.current?.abort();
    setStep("connect");
  }

  function config(found: Detection | null): IntegrationConfig | null {
    switch (found?.shape) {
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
        if (found.needsPicker && operations.size === 0) return null;
        return {
          shape: "openapi",
          openapi_document: found.view.openapi_document,
          base_url: base,
          endpoints: found.view.endpoints,
          operations: found.needsPicker ? [...operations] : null,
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
        return endpoint && found.config.graphql_schema.trim()
          ? { ...found.config, endpoint_url: endpoint }
          : null;
      }
    }
  }

  // A GraphQL API with no schema yet loads it with the shared key on Add:
  // one that refused introspection with no key, or answered it with an
  // error.
  const loadsWithKey =
    detection?.shape === "graphql" &&
    !detection.config.graphql_schema &&
    (detection.needsKey || (detection.apiError !== null && needsKeys));

  async function add() {
    setError(null);
    setKeyRefused(false);
    const missingKey = needsKeys && keys.some((key) => !keyValues[key]?.trim());
    const invalid =
      !name.trim() || signInErrors(signIn).length > 0 || missingKey;
    const found =
      detection?.shape === "graphql" && loadsWithKey && !invalid
        ? await schemaWithKey(detection)
        : detection;
    if (detection && !found) return;
    const body = config(found);
    if (invalid || !body) {
      setShowErrors(true);
      return;
    }
    // One account for everyone, or the user's own account: Add goes on to
    // the vendor's consent, in a tab that opens in the click, before the
    // awaits.
    const consent =
      !prefill?.returnTo &&
      signIn.authMethod === "oauth2" &&
      signIn.authMode === (own ? "individual" : "shared");
    const popup =
      consent && !opensOAuthInSystemBrowser()
        ? window.open("about:blank", "_blank")
        : null;
    setBusy(true);
    setLineErrors([]);
    try {
      const trimmedDescription = integrationDescription.trim();
      const typedKeys = needsKeys
        ? Object.fromEntries(keys.map((key) => [key, keyValues[key] ?? ""]))
        : null;
      const request: IntegrationCreate = {
        name: name.trim(),
        description: trimmedDescription || null,
        ...signInPayload(signIn),
        config: body,
        state: showAudience
          ? availabilityAfterAdd(audience, signIn)
          : undefined,
        organization_fields: own ? null : typedKeys,
        user_fields: own ? typedKeys : null,
      };
      const created = await createIntegration(request, own);
      toast.success(t("created", { name: created.name }));
      await refreshIntegrationLists();
      if (own && consent) {
        const page = integrationHref(created.id);
        if ((await signInToOwn(created, page, popup)) === "redirected") return;
        navigation.go(page, { replace: true });
        return;
      }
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
          const message = oauthFailureMessage(
            error,
            organizationCopy("failed")
          );
          if (message) toast.error(message);
        }
      }
      navigation.go(detail, { replace: true });
    } catch (error) {
      popup?.close();
      if (error instanceof FetchError)
        setLineErrors(error.info?.line_errors ?? []);
      // A refused key shows under the key field, where the user fixes it.
      if (needsKeys && isCredentialRefusal(error)) setKeyRefused(true);
      else if (!showRefusal(error))
        setError(fetchErrorDetail(error) ?? t("createFailed"));
      setBusy(false);
    }
  }

  /** The schema of a GraphQL API that refused introspection with no
   * sign-in, loaded with the entered key. Null when there is no key to send
   * or the load fails. */
  async function schemaWithKey(
    found: Extract<DetectedApi, { shape: "graphql" }>
  ): Promise<Detection | null> {
    const endpoint = normalizedUrl(baseUrl);
    const headerTemplate = signInPayload(signIn).header_template;
    if (!endpoint || !headerTemplate || !needsKeys) {
      setShowErrors(true);
      return null;
    }
    setBusy(true);
    try {
      const loaded = graphqlResult(
        await introspectGraphQL(endpoint, {
          header_template: headerTemplate,
          fields: keyValues,
        })
      );
      setDetection(loaded);
      return loaded;
    } catch (failure) {
      if (isCredentialRefusal(failure)) setKeyRefused(true);
      else
        setError(fetchErrorDetail(failure) ?? t("graphql.introspect.failed"));
      return null;
    } finally {
      setBusy(false);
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
      detectError ??
      (flow === "mcp_server"
        ? showErrors && !apiUrl
          ? t("mcp.url.error")
          : undefined
        : showErrors && (url.trim() ? !apiUrl : !file)
          ? t("api.url.error")
          : undefined);
    return (
      <Card padding={4}>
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
              variant={busy ? "disabled" : "primary"}
              onChange={(event) => {
                setUrl(event.target.value);
                editInput();
                setByHand(null);
              }}
            />
          </InputVertical>
          {flow === "api" && byHand && (
            <Section flexDirection="row" justifyContent="start" height="auto">
              <Button
                size="sm"
                prominence="secondary"
                onClick={addEndpointsByHand}
              >
                {t("detected.addByHand")}
              </Button>
            </Section>
          )}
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
                        editInput();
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
                  disabled={busy}
                  onClick={() => {
                    setFile(null);
                    setFileError(null);
                    editInput();
                  }}
                />
              )}
            </Section>
          )}
          {flow === "api" && fileError && (
            <InputErrorText type="error">{fileError}</InputErrorText>
          )}
          {detectError !== null && <SkippedOperations lines={skippedAll} />}
          <Section
            flexDirection="row"
            justifyContent="start"
            alignItems="center"
            gap={2}
            height="auto"
          >
            <Button
              prominence={step === "setup" ? "secondary" : "primary"}
              disabled={
                step !== "connect" ||
                busy ||
                readingFile ||
                (flow === "api" && fileError !== null)
              }
              onClick={next}
            >
              {t("continue")}
            </Button>
            {step === "detecting" && (
              <>
                <IconLoader size={16} />
                <Text font="secondary-body" color="text-03">
                  {t("detecting")}
                </Text>
              </>
            )}
          </Section>
        </Section>
      </Card>
    );
  }

  function summary(found: Detection): string {
    switch (found.shape) {
      case "mcp_server":
        if (found.probe.kind === "public")
          return t("mcp.probe.public", { count: found.probe.tool_count });
        if (found.probe.kind === "forbidden" && !canAdd)
          return t("mcp.probe.forbiddenCannotAdd");
        return t(`mcp.probe.${probeKey(found.probe)}`);
      case "openapi":
        return t("detected.openapi", { count: found.view.endpoints.length });
      case "rest":
        switch (found.warning?.reason) {
          case undefined:
            return t("detected.rest");
          case "notFound":
            return t("detected.restNotFound");
          case "tooLarge":
            return t("detected.restTooLarge", { detail: found.warning.detail });
          case "unreachable":
            return found.warning.blocked
              ? t("detected.restBlocked", { detail: found.warning.detail })
              : t("detected.restUnreachable");
        }
      case "graphql":
        if (found.apiError !== null) return found.apiError;
        return found.needsKey
          ? t("detected.graphqlNeedsKey")
          : t("detected.graphql", {
              queries: found.queries,
              mutations: found.mutations,
            });
    }
  }

  function foundCard(found: Detection) {
    const problem =
      (found.shape === "mcp_server" &&
        (found.probe.kind === "forbidden" ||
          (found.probe.kind === "oauth" &&
            found.probe.discovery.status !== "metadata_found"))) ||
      (found.shape === "rest" && found.warning !== null) ||
      (found.shape === "graphql" &&
        (found.needsKey || found.apiError !== null));
    if (found.shape === "mcp_server")
      return (
        <Card padding={4}>
          <Section gap={4} alignItems="stretch" height="auto">
            <Content
              font="main-ui-action"
              title={t("foundTitle")}
              description={problem ? undefined : summary(found)}
            />
            {problem && (
              <MessageCard variant="warning" title={summary(found)} />
            )}
          </Section>
        </Card>
      );
    const [urlTitle, urlError, valid] =
      found.shape === "graphql"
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
    const variable =
      found.shape === "openapi" || found.shape === "rest"
        ? serverVariable(baseUrl)
        : null;
    const variableHint =
      variable !== null ? t("rest.baseUrl.variable", { variable }) : undefined;
    // Shown until the user edits the URL that Onyx guessed.
    const guessed =
      found.shape === "openapi" &&
      found.baseUrlGuessed &&
      baseUrl === found.view.base_url;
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
          {found.shape === "graphql" && found.apiError !== null && (
            <Section flexDirection="row" justifyContent="start" height="auto">
              <Button
                size="sm"
                prominence="secondary"
                disabled={busy}
                onClick={detectAgain}
              >
                {t("detected.tryAgain")}
              </Button>
            </Section>
          )}
          <InputVertical
            title={urlTitle}
            error={
              showErrors && !valid ? (variableHint ?? urlError) : undefined
            }
            warning={
              variableHint ?? (guessed ? t("rest.baseUrl.guessed") : undefined)
            }
          >
            <InputTypeIn
              aria-label={urlTitle}
              value={baseUrl}
              variant={busy ? "disabled" : "primary"}
              onChange={(event) => {
                const value = event.target.value;
                const destination =
                  found.shape === "graphql" ? normalizedUrl : restBaseUrl;
                // The key of one API must not go to another.
                if (destination(value) !== destination(baseUrl)) clearKey();
                setBaseUrl(value);
              }}
            />
          </InputVertical>
          {found.shape === "graphql" &&
            (found.needsKey || found.apiError !== null || found.uploaded) && (
              <InputVertical
                title={t("graphql.schema.title")}
                error={
                  schemaTooLarge
                    ? t("api.tooLarge")
                    : !showErrors || found.config.graphql_schema
                      ? undefined
                      : // The key typed with the add loads the schema on Add.
                        needsKeys && loadsWithKey
                        ? undefined
                        : !found.needsKey
                          ? t("graphql.schema.required")
                          : own
                            ? t("graphql.schema.needsOwnKey")
                            : // Each user's own key gives no key field here.
                              signIn.authMode === "individual" &&
                                signIn.authMethod === "api_key"
                              ? t("graphql.schema.needsSharedKey", {
                                  option: signInCopy("optionTitle", {
                                    option: "api_shared",
                                  }),
                                })
                              : t("graphql.schema.needsKey")
                }
              >
                <InputSingleUpload
                  accept=".graphql,.graphqls,.gql,text/plain"
                  placeholder={t("graphql.schema.upload")}
                  variant={busy ? "disabled" : "primary"}
                  maxSizeKb={SPEC_MAX_SIZE_KB}
                  onFileSizeExceeded={() => setSchemaTooLarge(true)}
                  onReadingChange={setReadingSchema}
                  setValue={(text) => {
                    // A paste skips the file size check.
                    const tooLarge = specTextTooLarge(text);
                    setSchemaTooLarge(tooLarge);
                    if (tooLarge) return;
                    // A clear removes the schema, so Add does not send it.
                    const schema = text.trim() ? text : "";
                    // A read that ends after a new check or a clear is
                    // for a detection that is gone.
                    setDetection((current) =>
                      current === found
                        ? {
                            ...graphqlResult({
                              ...found.config,
                              graphql_schema: schema,
                            }),
                            needsKey: schema ? false : found.needsKey,
                            apiError: schema ? null : found.apiError,
                            uploaded: true,
                          }
                        : current
                    );
                  }}
                />
              </InputVertical>
            )}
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

  /** The setup of what Onyx found. Before a check, its empty form shows
   * what comes next. */
  function setupStep(found: Detection | null) {
    const Logo = integrationLogo({
      name,
      shape,
      server_url: shape === "mcp_server" ? url : baseUrl,
    });
    return (
      <Section gap={4} alignItems="stretch" height="auto">
        <Card padding={4}>
          <Section gap={4} alignItems="stretch" height="auto">
            <IntegrationNameField
              icon={Logo}
              value={name}
              onChange={(value) => {
                nameChosen.current = true;
                setName(value);
              }}
              showErrors={showErrors && found !== null}
              disabled={busy}
            />
            <InputVertical title={t("description.title")} suffix="optional">
              <InputTextArea
                aria-label={t("description.title")}
                placeholder={t("description.placeholder")}
                rows={3}
                value={integrationDescription}
                variant={busy ? "disabled" : "primary"}
                onChange={(event) => {
                  descriptionChosen.current = true;
                  setIntegrationDescription(event.target.value);
                }}
              />
            </InputVertical>
          </Section>
        </Card>
        {found && foundCard(found)}
        <IntegrationSignInCard
          draft={signIn}
          onChange={(draft) => {
            setSignIn(draft);
            setError(null);
            setKeyRefused(false);
          }}
          methods={methods}
          shape={shape}
          showErrors={showErrors && found !== null}
          disabled={busy}
          keyValues={keyValues}
          detected={
            found?.shape === "mcp_server" ||
            (found?.shape === "openapi" && found.view.detected_sign_in)
              ? detected
              : undefined
          }
          registrationUnavailable={registrationUnavailable}
          onKeyValuesChange={(values) => {
            setKeyUrl(normalizedUrl(url));
            setKeyValues(values);
            setError(null);
            setKeyRefused(false);
          }}
          keyError={keyRefused ? signInCopy("keyRefused") : undefined}
          personal={own}
        />
        {showAudience && (
          <IntegrationSection title={accessCopy("title")}>
            <IntegrationAccessFields
              name={name.trim()}
              policy={audience}
              onPolicyChange={setAudience}
              createSignIn={signIn}
              disabled={busy}
            />
          </IntegrationSection>
        )}
        {shape === "mcp_server" && (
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

  // Customize adds the user's own integration: the page says who can use it.
  const description = own
    ? t("personalDescription", { flow, share: canShare ? "yes" : "no" })
    : t(`modal.${flow}.description`);
  const atCap = salesHandoffParts(
    capsT(flow === "mcp_server" ? "mcpServersTooltip" : "customApisTooltip"),
    capHandoff
  );
  const body = flowAtCap ? (
    <MessageCard
      variant="warning"
      title={capsT("title")}
      description={atCap.text}
      rightChildren={
        atCap.action && <SalesActionButton action={atCap.action} size="sm" />
      }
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
      {connectStep()}
      {step === "setup" && flow === "mcp_server" && (
        <CatalogSuggestion serverUrl={url} />
      )}
      <ReadOnlyRegion readOnly={step !== "setup"} tooltip={t("locked")}>
        {setupStep(step === "setup" ? detection : null)}
      </ReadOnlyRegion>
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
      cancel={
        <Button prominence="secondary" disabled={busy} onClick={onClose}>
          {t("cancel")}
        </Button>
      }
      submit={
        <Button
          disabled={busy || readingSchema || step !== "setup"}
          onClick={() => void add()}
        >
          {busy ? t("adding") : t("submit")}
        </Button>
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
