"use client";

import { Fragment, useEffect, useRef, useState } from "react";
import { useLocale, useTranslations } from "next-intl";
import { useSWRConfig } from "swr";
import {
  BasicModalFooter,
  Button,
  Card,
  Collapsible,
  FilePickerButton,
  InputSingleSelect,
  InputTypeIn,
  MessageCard,
  Modal,
  SelectCard,
  Text,
  Tooltip,
} from "@opal/components";
import {
  CardGrid,
  Content,
  InputErrorText,
  InputVertical,
  Section,
  toast,
} from "@opal/layouts";
import { IconLoader } from "@opal/loaders";
import { SvgPlug, SvgUploadCloud, SvgX } from "@opal/icons";
import type { IconFunctionComponent } from "@opal/types";
import { useNavigation } from "@opal/navigation";
import { appType, getAppTypeLogo } from "@/lib/integrations/registry";
import {
  integrationHref,
  type NewIntegrationPrefill,
} from "@/lib/customize/paths";
import { FetchError } from "@/lib/fetcher";
import {
  useAdminIntegrations,
  useIntegrationPresets,
} from "@/lib/integrations/hooks";
import { createIntegration } from "@/lib/integrations/svc";
import type {
  AuthMethod,
  EndpointLineError,
  IntegrationConfig,
  IntegrationPreset,
  IntegrationShape,
  McpTransport,
} from "@/lib/integrations/types";
import { integrationDetailHref } from "@/lib/integrations/utils";
import { streamMCPServerProbe } from "@/lib/mcp/svc";
import type { MCPSetupProbeResult } from "@/lib/mcp/types";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import {
  hasSuggestedMcpServer,
  SUGGESTED_MCP_PLUGINS,
} from "@/lib/plugins/catalog";
import { SWR_KEYS } from "@/lib/swr-keys";
import { Permission } from "@/lib/types";
import CredentialFieldInputs from "@/sections/integrations/CredentialFieldInputs";
import {
  detectApi,
  isNotThisKind,
  restBaseUrl,
  SPEC_MAX_SIZE_KB,
  type DetectedApi,
  type SpecFile,
} from "@/sections/integrations/detectApi";
import {
  INTEGRATION_SHAPE_ICONS,
  useIntegrationLabels,
} from "@/sections/integrations/integrationLabels";
import {
  SignInMethodFields,
  SignInModeField,
} from "@/sections/integrations/IntegrationSignInFields";
import PresetSetupPanel from "@/sections/integrations/PresetSetupPanel";
import {
  EndpointLinesField,
  SkippedOperations,
} from "@/sections/integrations/RestEndpointFields";
import {
  DEFAULT_SIGN_IN,
  normalizedUrl,
  presetAuthMethods,
  SIGN_IN_METHODS,
  signInErrors,
  signInPayload,
  type SignInDraft,
} from "@/sections/integrations/signIn";
import { capReached } from "@/lib/playground/caps";
import {
  refreshPlaygroundCaps,
  usePlaygroundCaps,
} from "@/lib/playground/hooks";

export type AddIntegrationStart =
  | { kind: "mcp_server" }
  | { kind: "api" }
  | { kind: "catalog" }
  | { kind: "prefill"; prefill: NewIntegrationPrefill };

type Flow = "mcp_server" | "api" | "catalog";
type Step = "catalog" | "connect" | "detecting" | "setup";
type McpProbe = MCPSetupProbeResult | { kind: "forbidden" };
type Detection =
  | { shape: "mcp_server"; probe: McpProbe }
  | { shape: "preset"; preset: IntegrationPreset }
  | DetectedApi;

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
      return {
        ...DEFAULT_SIGN_IN,
        authMode: "individual",
        authMethod: "api_key",
      };
    default:
      return {
        ...DEFAULT_SIGN_IN,
        authMethod: "oauth2",
        providerMode: "discovery",
      };
  }
}

function presetSignIn(preset: IntegrationPreset): SignInDraft {
  const first = presetAuthMethods(preset)[0];
  return {
    ...DEFAULT_SIGN_IN,
    authMode: first ? "individual" : "none",
    authMethod: first ?? null,
    providerMode: "preset",
  };
}

function presetLogo(preset: IntegrationPreset): IconFunctionComponent {
  return getAppTypeLogo(appType(preset.id));
}

interface AddIntegrationModalProps {
  /** Admin adds to either library; Customize adds to the user's own. */
  from: "admin" | "customize";
  start: AddIntegrationStart;
  onClose: () => void;
}

/** Adds an integration in two steps: a name and a URL, then the sign-in
 * that Onyx detected. The detail page holds the rest. */
export default function AddIntegrationModal({
  from,
  start,
  onClose,
}: AddIntegrationModalProps) {
  const t = useTranslations("admin.integrations.add");
  const labels = useIntegrationLabels();
  const locale = useLocale();
  const navigation = useNavigation();
  const { mutate } = useSWRConfig();
  const { isGlobalHolder } = usePermissionAuthority(Permission.MANAGE_ACTIONS);
  const canChooseOrganization = from === "admin" && isGlobalHolder;
  const prefill = start.kind === "prefill" ? start.prefill : null;
  const flow: Flow = start.kind === "prefill" ? "mcp_server" : start.kind;
  const capsT = useTranslations("common.playground.caps");
  const { caps } = usePlaygroundCaps();
  const mcpAtCap = capReached(caps.mcp_servers);
  // A deep link can open a kind the menu greys out at its cap.
  const flowAtCap =
    (flow === "mcp_server" && mcpAtCap) ||
    (flow === "api" && capReached(caps.custom_apis));
  const presets = useIntegrationPresets(flow === "catalog");
  // A built-in app can be added once, so the catalog leaves out added presets.
  const integrations = useAdminIntegrations(flow === "catalog");

  // A link with a bad URL opens the form with the URL error.
  const badPrefillUrl = prefill !== null && !normalizedUrl(prefill.serverUrl);
  const [step, setStep] = useState<Step>(
    flow === "catalog"
      ? "catalog"
      : prefill && !badPrefillUrl
        ? "detecting"
        : "connect"
  );
  const [name, setName] = useState(prefill?.name ?? "");
  const [url, setUrl] = useState(prefill?.serverUrl ?? "");
  const [file, setFile] = useState<SpecFile | null>(null);
  const [readingFile, setReadingFile] = useState(false);
  const [fileError, setFileError] = useState<string | null>(null);
  const [detectError, setDetectError] = useState<string | null>(null);
  // The operations of a spec that gave no actions, shown with the error.
  const [skippedAll, setSkippedAll] = useState<string[]>([]);
  const [detection, setDetection] = useState<Detection | null>(null);
  const [signIn, setSignIn] = useState<SignInDraft>(DEFAULT_SIGN_IN);
  const [transport, setTransport] = useState<McpTransport>(
    prefill?.transport ?? "STREAMABLE_HTTP"
  );
  const [endpoints, setEndpoints] = useState("");
  // The base URL of a spec with no single server URL.
  const [baseUrl, setBaseUrl] = useState("");
  const [lineErrors, setLineErrors] = useState<EndpointLineError[]>([]);
  const [orgCredentials, setOrgCredentials] = useState<Record<string, string>>(
    {}
  );
  // Null until the user picks: the prefill decides.
  const [ownerChoice, setOwnerChoice] = useState<boolean | null>(null);
  const forOrganization = ownerChoice ?? prefill?.forOrganization === true;
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [showErrors, setShowErrors] = useState(badPrefillUrl);
  const [busy, setBusy] = useState(false);
  // Each detection gets a new run; Back and close drop the run in flight.
  const run = useRef<AbortController | null>(null);
  // Continue with these inputs again returns to the setup step as it was.
  // Null after a failed check, so Continue checks again.
  const detectedFrom = useRef<DetectionInputs | null>(null);
  // The owner belongs to the draft of one catalog item.
  const pickedTile = useRef<string | null>(null);

  // The prefill's server is checked once: when the modal opens below the MCP
  // cap, or later if the cap clears while it is open.
  const prefillChecked = useRef(false);
  useEffect(() => {
    if (prefill && !badPrefillUrl && !flowAtCap && !prefillChecked.current) {
      prefillChecked.current = true;
      void probeMcp(prefill.name, prefill.serverUrl);
    }
    // Only the cap can change: the prefill is where this modal starts.
  }, [flowAtCap]);
  useEffect(
    () => () => {
      run.current?.abort();
      // An aborted check did not happen: development's Strict Mode replays
      // the setup after this cleanup, and the replay must check again.
      prefillChecked.current = false;
    },
    []
  );

  const shape: Exclude<IntegrationShape, "custom"> =
    detection === null
      ? "mcp_server"
      : detection.shape === "rest"
        ? "openapi"
        : detection.shape;
  const methods: readonly AuthMethod[] =
    shape !== "preset"
      ? SIGN_IN_METHODS[shape]
      : detection?.shape === "preset"
        ? presetAuthMethods(detection.preset)
        : [];

  function newRun(): AbortController {
    run.current?.abort();
    run.current = new AbortController();
    return run.current;
  }

  function enterSetup(
    next: Detection,
    signInDraft: SignInDraft,
    inputs: DetectionInputs | null
  ) {
    detectedFrom.current = inputs;
    setDetection(next);
    setSignIn(signInDraft);
    setShowErrors(false);
    setLineErrors([]);
    setStep("setup");
  }

  async function probeMcp(nextName: string, serverUrl: string) {
    const controller = newRun();
    setName(nextName);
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
        : { url: normalizedUrl(serverUrl), file: null }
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
    if (detected.shape === "openapi") setBaseUrl(detected.view.base_url);
    // A check again of the same REST API keeps the draft.
    const sameRestApi =
      detected.shape === "rest" &&
      detection?.shape === "rest" &&
      detected.baseUrl === detection.baseUrl;
    if (!sameRestApi) setEndpoints("");
    // Most APIs take a key; the method is ready for a later choice of sign-in.
    enterSetup(
      detected,
      sameRestApi ? signIn : { ...DEFAULT_SIGN_IN, authMethod: "api_key" },
      detected.shape === "rest" && detected.warning !== null
        ? null
        : { url: apiUrl, file }
    );
  }

  function pickPreset(preset: IntegrationPreset) {
    setName(preset.name);
    setOrgCredentials({});
    enterSetup({ shape: "preset", preset }, presetSignIn(preset), null);
  }

  function next() {
    setShowErrors(true);
    setDetectError(null);
    if (!name.trim()) return;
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
      if (target) void probeMcp(name, target);
      return;
    }
    if (!target && !file) return;
    void detectCustomApi(target);
  }

  function back() {
    run.current?.abort();
    setStep(flow === "catalog" ? "catalog" : "connect");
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
        return {
          shape: "openapi",
          openapi_document: detection.view.openapi_document,
          base_url: base,
          endpoints: detection.view.endpoints,
        };
      }
      case "rest": {
        const lines = endpoints.split("\n");
        if (!lines.some((line) => line.trim())) return null;
        return {
          shape: "openapi",
          openapi_document: null,
          base_url: detection.baseUrl,
          endpoints: lines,
        };
      }
      case "graphql":
        return detection.config;
      case "preset": {
        const { preset } = detection;
        const missing = preset.required_org_credential_fields.some(
          (field) => !orgCredentials[field.key]?.trim()
        );
        if (missing) return null;
        return {
          shape: "preset",
          preset_id: preset.id,
          organization_credentials: preset.required_org_credential_fields.length
            ? orgCredentials
            : null,
        };
      }
    }
  }

  async function add() {
    const body = config();
    const errors = signInErrors(signIn);
    if (!body || errors.length > 0) {
      setShowErrors(true);
      if (errors.length > 0) setAdvancedOpen(true);
      return;
    }
    setBusy(true);
    setLineErrors([]);
    try {
      const created = await createIntegration({
        for_organization: canChooseOrganization && forOrganization,
        name: name.trim(),
        description: null,
        ...signInPayload(signIn),
        config: body,
      });
      void refreshPlaygroundCaps();
      toast.success(t("created", { name: created.name }));
      if (prefill?.returnTo) {
        await Promise.all([
          mutate(SWR_KEYS.integrations),
          mutate(SWR_KEYS.adminIntegrations),
        ]);
        navigation.go(prefill.returnTo);
        return;
      }
      if (from === "admin") {
        void mutate(SWR_KEYS.adminIntegrations);
        navigation.go(
          integrationDetailHref(
            created.id,
            created.needs_setup ? "configuration" : "actions"
          )
        );
      } else {
        // The member page reads the new integration from the list.
        await mutate(SWR_KEYS.integrations);
        navigation.go(integrationHref(created.id));
      }
    } catch (error) {
      if (error instanceof FetchError)
        setLineErrors(error.info?.line_errors ?? []);
      toast.error(error instanceof Error ? error.message : t("createFailed"));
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

  function summary(found: Detection): string {
    switch (found.shape) {
      case "mcp_server":
        return probeSummary(found.probe);
      case "preset":
        return t("detected.preset");
      case "openapi":
        return found.view.skipped.length > 0
          ? t("detected.openapiSkipped", {
              count: found.view.endpoints.length,
              skipped: found.view.skipped.length,
            })
          : t("detected.openapi", { count: found.view.endpoints.length });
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

  const named = (flow === "catalog" || prefill) && step === "setup";
  const title = named
    ? t("modal.namedTitle", { name })
    : t(`modal.${flow}.title`);
  const showAdvanced =
    signIn.authMode !== "none" ||
    detection?.shape === "mcp_server" ||
    canChooseOrganization;

  function catalogStep() {
    if (presets.isLoading || integrations.isLoading) return <IconLoader />;
    const addedPresetIds = new Set(
      (integrations.data ?? []).map((integration) => integration.preset_id)
    );
    // Without the integrations list, the modal cannot tell which presets are added.
    const presetsLoadFailed = presets.error || integrations.error;
    const tiles = [
      ...(presetsLoadFailed ? [] : (presets.data ?? []))
        .filter(
          (preset) =>
            !hasSuggestedMcpServer(preset.id) && !addedPresetIds.has(preset.id)
        )
        .map((preset) => ({
          id: preset.id,
          name: preset.name,
          icon: presetLogo(preset),
          kind: labels.shape({ shape: "preset" }),
          capped: false,
          onPick: () => pickPreset(preset),
        })),
      ...SUGGESTED_MCP_PLUGINS.map((server) => ({
        id: server.id,
        name: server.name,
        icon: server.icon,
        kind: labels.shape({ shape: "mcp_server" }),
        capped: mcpAtCap,
        onPick: () => void probeMcp(server.name, server.serverUrl),
      })),
    ].sort((a, b) =>
      a.name.localeCompare(b.name, locale, { sensitivity: "base" })
    );
    return (
      <Section gap={4} alignItems="stretch" height="auto">
        {presetsLoadFailed && (
          <MessageCard variant="error" title={t("preset.loadFailed")} />
        )}
        <CardGrid columns="one-to-four">
          {tiles.map((tile) => {
            const card = (
              <SelectCard
                padding={2}
                role="button"
                aria-label={tile.name}
                tabIndex={0}
                state="empty"
                disabled={tile.capped}
                onClick={() => {
                  // The same tile again restores its draft; a failed server
                  // check runs again.
                  const failedCheck =
                    detection?.shape === "mcp_server" &&
                    (detection.probe.kind === "unreachable" ||
                      detection.probe.kind === "forbidden");
                  if (
                    pickedTile.current === tile.id &&
                    detection !== null &&
                    !failedCheck
                  ) {
                    setStep("setup");
                    return;
                  }
                  // A detection of another tile is not this tile's draft.
                  setDetection(null);
                  setOwnerChoice(null);
                  pickedTile.current = tile.id;
                  tile.onPick();
                }}
              >
                <Content
                  icon={tile.icon}
                  title={tile.name}
                  titleMaxLines={2}
                  description={tile.kind}
                />
              </SelectCard>
            );
            return tile.capped ? (
              <Tooltip key={tile.id} tooltip={capsT("mcpServersTooltip")}>
                {card}
              </Tooltip>
            ) : (
              <Fragment key={tile.id}>{card}</Fragment>
            );
          })}
        </CardGrid>
      </Section>
    );
  }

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
          title={t("name.title")}
          error={showErrors && !name.trim() ? t("name.required") : undefined}
        >
          <InputTypeIn
            aria-label={t("name.title")}
            placeholder={t("name.placeholder")}
            value={name}
            onChange={(event) => setName(event.target.value)}
          />
        </InputVertical>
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

  function setupStep(found: Detection) {
    const unreachable =
      found.shape === "mcp_server" && found.probe.kind === "unreachable";
    return (
      <Section gap={4} alignItems="stretch" height="auto">
        <Card padding={2} border="solid">
          <Content
            icon={
              found.shape === "preset"
                ? presetLogo(found.preset)
                : INTEGRATION_SHAPE_ICONS[shape]
            }
            title={name}
            description={unreachable ? undefined : summary(found)}
          />
        </Card>
        {unreachable && (
          <MessageCard variant="warning" title={summary(found)} />
        )}
        {found.shape === "openapi" && (
          <SkippedOperations lines={found.view.skipped} />
        )}
        {found.shape === "openapi" && found.baseUrlGuessed && (
          <InputVertical
            title={t("rest.baseUrl.title")}
            error={
              showErrors && !restBaseUrl(baseUrl)
                ? t("rest.baseUrl.required")
                : undefined
            }
          >
            <InputTypeIn
              aria-label={t("rest.baseUrl.title")}
              placeholder={t("rest.baseUrl.placeholder")}
              value={baseUrl}
              variant={busy ? "disabled" : "primary"}
              onChange={(event) => setBaseUrl(event.target.value)}
            />
          </InputVertical>
        )}
        {found.shape === "preset" && (
          <CredentialFieldInputs
            fields={found.preset.required_org_credential_fields}
            values={orgCredentials}
            onChange={setOrgCredentials}
            disabled={busy}
            error={(field) =>
              showErrors && !orgCredentials[field.key]?.trim()
                ? t("preset.credentialRequired")
                : undefined
            }
          />
        )}
        <SignInModeField
          draft={signIn}
          onChange={setSignIn}
          methods={methods}
          shape={shape}
          showErrors={showErrors}
          disabled={busy}
        />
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
        {showAdvanced && (
          <Collapsible
            title={t("advanced")}
            open={advancedOpen}
            onOpenChange={setAdvancedOpen}
          >
            <Section gap={4} alignItems="stretch" height="auto">
              <SignInMethodFields
                draft={signIn}
                onChange={setSignIn}
                methods={methods}
                shape={shape}
                showErrors={showErrors}
                disabled={busy}
              />
              {found.shape === "mcp_server" && (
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
              )}
              {canChooseOrganization && (
                <InputVertical
                  title={t("owner.title")}
                  description={
                    forOrganization
                      ? t("owner.organizationDescription")
                      : t("owner.personalDescription")
                  }
                >
                  <InputSingleSelect
                    placeholder={t("owner.title")}
                    value={forOrganization ? "organization" : "personal"}
                    defaultOption="personal"
                    disabled={busy}
                    options={[
                      { value: "personal", title: t("owner.personal") },
                      {
                        value: "organization",
                        title: t("owner.organization"),
                      },
                    ]}
                    onValueChange={(value) =>
                      setOwnerChoice(value === "organization")
                    }
                  />
                </InputVertical>
              )}
            </Section>
          </Collapsible>
        )}
      </Section>
    );
  }

  const backButton =
    step === "connect" ? (
      <Button prominence="secondary" onClick={onClose}>
        {t("cancel")}
      </Button>
    ) : (
      <Button prominence="secondary" disabled={busy} onClick={back}>
        {t("back")}
      </Button>
    );

  return (
    <Modal open onOpenChange={(open) => !open && !busy && onClose()}>
      <Modal.Content
        width={
          step === "catalog" ||
          (step === "setup" && detection?.shape === "preset")
            ? "lg"
            : "sm"
        }
        height="fit"
        maxHeight="80dvh"
      >
        <Modal.Header
          icon={SvgPlug}
          title={title}
          description={
            step !== "setup" ? t(`modal.${flow}.description`) : undefined
          }
          onClose={busy ? undefined : onClose}
        />
        <Modal.Body padding={4} gap={4} alignItems="stretch">
          {flowAtCap && (
            <MessageCard
              variant="warning"
              title={capsT("title")}
              description={capsT(
                flow === "mcp_server"
                  ? "mcpServersTooltip"
                  : "customApisTooltip"
              )}
            />
          )}
          {!flowAtCap && step === "catalog" && catalogStep()}
          {!flowAtCap && step === "connect" && connectStep()}
          {!flowAtCap && step === "detecting" && (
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
          {!flowAtCap &&
            step === "setup" &&
            detection &&
            (detection.shape === "preset" ? (
              // Narrow screens put the setup panel above the fields. Wide
              // screens pin it beside the fields, scrolling on its own; the
              // max height leaves room for the modal header and footer.
              <Section
                justifyContent="start"
                alignItems="stretch"
                gap={4}
                height="auto"
                className="md:flex-row-reverse md:items-start"
              >
                <Section
                  justifyContent="start"
                  alignItems="stretch"
                  height="auto"
                  className="md:w-80 md:shrink-0 md:sticky md:top-4 md:max-h-[calc(80dvh-16rem)] md:overflow-y-auto"
                >
                  <PresetSetupPanel preset={detection.preset} />
                </Section>
                <Section
                  alignItems="stretch"
                  height="auto"
                  className="md:min-w-0 md:flex-1"
                >
                  {setupStep(detection)}
                </Section>
              </Section>
            ) : (
              setupStep(detection)
            ))}
        </Modal.Body>
        {!flowAtCap && step !== "catalog" && (
          <Modal.Footer>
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
          </Modal.Footer>
        )}
      </Modal.Content>
    </Modal>
  );
}
