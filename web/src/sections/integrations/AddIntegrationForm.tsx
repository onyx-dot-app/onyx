"use client";

import { useEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";
import { useTranslations } from "next-intl";
import {
  BasicModalFooter,
  Button,
  FilePickerButton,
  MessageCard,
  Presence,
  ReadOnlyRegion,
  Text,
} from "@opal/components";
import { InputErrorText, InputVertical, Section } from "@opal/layouts";
import { SvgPlus, SvgUploadCloud, SvgX } from "@opal/icons";
import { useNavigation } from "@opal/navigation";
import {
  parseNewIntegrationPrefill,
  type NewIntegrationPrefill,
} from "@/lib/customize/paths";
import {
  FetchError,
  fetchErrorDetail,
  isCredentialRefusal,
} from "@/lib/fetcher";
import {
  revealFirstError,
  useFinishIntegrationCreate,
} from "@/lib/integrations/create";
import { introspectGraphQL } from "@/lib/integrations/svc";
import type {
  EndpointLineError,
  GraphQLConfig,
  IntegrationAccessDraft,
  IntegrationConfig,
  IntegrationShape,
  McpTransport,
} from "@/lib/integrations/types";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { capReached } from "@/lib/playground/caps";
import { usePlaygroundCaps } from "@/lib/playground/hooks";
import { Permission } from "@/lib/types";
import useUnsavedChangesGuard from "@/hooks/useUnsavedChangesGuard";
import UnsavedChangesModal from "@/sections/modals/UnsavedChangesModal";
import {
  detectApi,
  isNotThisKind,
  restBaseUrl,
  SPEC_MAX_SIZE_KB,
  type DetectedApi,
  type SpecFile,
} from "@/sections/integrations/detectApi";
import { integrationLogo } from "@/sections/integrations/integrationLogo";
import IntegrationSignInSection from "@/sections/integrations/IntegrationSignInSection";
import { CreatePage } from "@/sections/customize/CustomizePanel";
import { useListCrumb } from "@/sections/customize/useListCrumb";
import CatalogSuggestion from "@/sections/integrations/CatalogSuggestion";
import UseExistingSuggestion from "@/sections/integrations/UseExistingSuggestion";
import IntegrationAccessSection, {
  EMPTY_ACCESS_DRAFT,
} from "@/sections/integrations/IntegrationAccessSection";
import IntegrationIdentitySection from "@/sections/integrations/IntegrationIdentitySection";
import IntegrationAdvancedSection, {
  advancedFields,
} from "@/sections/integrations/IntegrationAdvancedSection";
import DetailSection from "@/sections/customize/DetailSection";
import IntegrationUrlInput from "@/sections/integrations/IntegrationUrlInput";
import {
  useIntegrationUrlCheck,
  type UrlProbeOutcome,
} from "@/sections/integrations/useIntegrationUrlCheck";
import GraphQLFields from "@/sections/integrations/GraphQLFields";
import OperationPicker from "@/sections/integrations/OperationPicker";
import RestEndpointFields, {
  restDraftFrom,
  SkippedOperations,
  type RestDraft,
} from "@/sections/integrations/RestEndpointFields";
import {
  DEFAULT_SIGN_IN,
  keyFieldNames,
  mcpSignIn,
  normalizedUrl,
  personalSignIn,
  probeServer,
  signInDraftFromDetected,
  signInErrors,
  signInPayload,
  type McpProbe,
  type ReachedProbe,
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
type Detection = { shape: "mcp_server"; probe: ReachedProbe } | DetectedApi;

/** What a check found, with the URL and spec file that it checked. */
interface Checked {
  found: Detection;
  url: string | null;
  file: SpecFile | null;
}

const EMPTY_REST: RestDraft = { document: null, baseUrl: "", endpoints: "" };
/** The time between the entries of the sections that a first check shows,
 * so they arrive one after another. */
const REVEAL_STAGGER_MS = 80;
/** A check again often answers at once; the spinner stays this long, so
 * the user sees that it ran. */
const RECHECK_MIN_MS = 300;

function recheckPause(): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, RECHECK_MIN_MS));
}

/** The name that users see: the spec title, the MCP server name or its
 * resource name, or the host without a leading `api.`, `mcp.` or `www.`. An
 * IP address or localhost names no service, so the name stays empty. */
function suggestedName({ found, url }: Checked): string {
  const title =
    found.shape === "mcp_server"
      ? found.probe.kind === "public"
        ? found.probe.server_name
        : found.probe.kind === "oauth" || found.probe.kind === "auth_unknown"
          ? found.probe.resource_name
          : undefined
      : found.shape === "openapi"
        ? found.view.title
        : undefined;
  if (title?.trim()) return title.trim();
  if (!url) return "";
  const host = new URL(url).hostname;
  if (
    host === "localhost" ||
    host.startsWith("[") ||
    /^\d{1,3}(\.\d{1,3}){3}$/.test(host)
  )
    return "";
  return host.replace(/^(api|mcp|www)\./, "");
}

interface AddIntegrationFormProps {
  /** Admin adds for the organization; Customize adds the user's own. */
  from: "admin" | "customize";
  start: AddIntegrationStart;
  onClose: () => void;
}

/** Adds an integration in one page that grows in three steps: where it is;
 * after Onyx checks it, its name and description; after Continue, the
 * endpoints of an API, the sign-in, who can use it and the transport. Add
 * saves all of it in one request. */
export default function AddIntegrationForm({
  from,
  start,
  onClose,
}: AddIntegrationFormProps) {
  const t = useTranslations("admin.integrations.add");
  const showRefusal = usePlaygroundRefusalToast();
  const signInCopy = useTranslations("admin.integrations.signIn");
  const navigation = useNavigation();
  const listCrumb = useListCrumb("integrations");
  const finishCreate = useFinishIntegrationCreate();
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
  const showAudience = from === "admin" && canShare;
  const urlKey = flow === "mcp_server" ? "mcp.url" : "api.url";

  // The last check that passed. The sections after the URL show from the
  // first one, and stay: a later edit of the URL locks them with their
  // drafts.
  const [checked, setChecked] = useState<Checked | null>(null);
  // Each field below is null until the user changes it, and then shows
  // what the last check found. A name that a link gave counts as changed.
  const [nameDraft, setNameDraft] = useState<string | null>(
    prefill?.name ?? null
  );
  const [descriptionDraft, setDescriptionDraft] = useState<string | null>(null);
  const [signInDraft, setSignInDraft] = useState<SignInDraft | null>(null);
  // These hold for the API or server that the user changed them for.
  const [transportDraft, setTransportDraft] = useState<McpTransport | null>(
    null
  );
  const [restDraft, setRestDraft] = useState<RestDraft | null>(null);
  const [graphqlDraft, setGraphqlDraft] = useState<GraphQLConfig | null>(null);
  const [operationsDraft, setOperationsDraft] =
    useState<ReadonlySet<string> | null>(null);
  const [file, setFile] = useState<SpecFile | null>(null);
  const [readingFile, setReadingFile] = useState(false);
  const [fileError, setFileError] = useState<string | null>(null);
  // A URL that answered 404 or that Onyx cannot reach: the user fixes it, or
  // adds endpoints by hand.
  const [byHand, setByHand] = useState<DetectedApi | null>(null);
  // The operations of a spec that gave no actions, shown with the error.
  const [skippedAll, setSkippedAll] = useState<string[]>([]);
  // Each new API gives the endpoint fields a new start.
  const [apiKey, setApiKey] = useState(0);
  const [keyValues, setKeyValues] = useState<Record<string, string>>({});
  const [audience, setAudience] =
    useState<IntegrationAccessDraft>(EMPTY_ACCESS_DRAFT);
  const [lineErrors, setLineErrors] = useState<EndpointLineError[]>([]);
  // A spec or schema import in flight; Add waits for it.
  const [loadingSchema, setLoadingSchema] = useState(false);
  // A refused or failed import; Add would send the old spec, so it waits.
  const [importError, setImportError] = useState<string | null>(null);
  const [showErrors, setShowErrors] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [keyRefused, setKeyRefused] = useState(false);
  // Continue after the name shows the other sections, which then stay.
  const [setupShown, setSetupShown] = useState(false);
  const bodyRef = useRef<HTMLDivElement>(null);
  const signInRef = useRef<HTMLDivElement>(null);

  const urlCheck = useIntegrationUrlCheck<Checked>({
    initialUrl: null,
    initialValue: prefill?.serverUrl,
    invalidError: t(`${urlKey}.error`),
    probe: (target, signal) =>
      flow === "mcp_server"
        ? probeMcp(target, signal)
        : detectCustomApi(target, file),
    onPassed: (_url, next) => enterSetup(next),
  });
  const url = urlCheck.inputProps.value;
  const revealed = checked !== null;
  // The sections can change only while the URL is the one that passed.
  const ready =
    revealed && urlCheck.state !== "changed" && urlCheck.state !== "checking";

  const unsavedChanges = useUnsavedChangesGuard({
    isDirty:
      !busy &&
      (revealed ||
        file !== null ||
        url.trim() !== (prefill?.serverUrl ?? "").trim()),
  });

  /** The key and its refusal are for one server or API only. */
  function clearKey() {
    setKeyValues({});
    setKeyRefused(false);
  }

  // The prefill's server is checked once the caps are known: when the form
  // opens below the MCP cap, or later if the cap clears while it is open.
  const prefillChecked = useRef(false);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- starts the server detection request for the prefilled URL once the playground caps load below the MCP cap
  useEffect(() => {
    if (prefill && !capsLoading && !flowAtCap && !prefillChecked.current) {
      prefillChecked.current = true;
      void urlCheck.check();
    }
    // Only the caps can change: the prefill is where this form starts.
  }, [capsLoading, flowAtCap]);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- focuses the URL input on mount and marks the prefill check undone on unmount, for the Strict Mode replay
  useEffect(() => {
    // The form opens on the URL, ready to type.
    if (!prefill) urlCheck.inputProps.ref.current?.focus();
    return () => {
      // An aborted check did not happen: development's Strict Mode replays
      // the setup after this cleanup, and the replay must check again.
      prefillChecked.current = false;
    };
  }, []);

  const found = checked?.found ?? null;
  const shape: IntegrationShape =
    found === null
      ? flow === "api"
        ? "openapi"
        : "mcp_server"
      : found.shape === "rest"
        ? "openapi"
        : found.shape;
  const name = nameDraft ?? (checked ? suggestedName(checked) : "");
  const integrationDescription =
    descriptionDraft ??
    (found?.shape === "openapi" ? (found.view.description ?? "") : "");
  // A GraphQL API that refused introspection needs a key. Otherwise, with
  // no sign-in in the spec, Onyx reached the API with no credential or
  // found no sign-in to ask for, so the API starts with no sign-in.
  const foundSignIn =
    found?.shape === "mcp_server"
      ? mcpSignIn(found.probe)
      : found?.shape === "openapi" && found.view.detected_sign_in
        ? signInDraftFromDetected(found.view.detected_sign_in)
        : found?.shape === "graphql" && found.needsKey
          ? {
              ...DEFAULT_SIGN_IN,
              authMode: "shared" as const,
              authMethod: "api_key" as const,
            }
          : DEFAULT_SIGN_IN;
  const signIn =
    signInDraft ?? (own ? personalSignIn(foundSignIn) : foundSignIn);
  // A probe with no transport falls back to the default, not to the
  // transport of the server checked before.
  const transport =
    transportDraft ??
    (found?.shape === "mcp_server" && found.probe.kind !== "forbidden"
      ? found.probe.transport
      : null) ??
    (prefill &&
    (checked === null || checked.url === normalizedUrl(prefill.serverUrl))
      ? prefill.transport
      : "STREAMABLE_HTTP");
  const rest =
    restDraft ??
    (found?.shape === "openapi"
      ? restDraftFrom(found.view)
      : found?.shape === "rest"
        ? { ...EMPTY_REST, baseUrl: found.baseUrl }
        : EMPTY_REST);
  const graphql =
    graphqlDraft ?? (found?.shape === "graphql" ? found.config : null);
  const operations =
    operationsDraft ??
    new Set(
      found?.shape === "openapi"
        ? (found.view.operation_keys ?? []).filter((key) =>
            key.startsWith("GET ")
          )
        : []
    );
  const keys = keyFieldNames(signIn);
  // The key is typed with the add: one key for everyone in Admin, the
  // user's own key in Customize.
  const needsKeys =
    signIn.authMethod === "api_key" &&
    signIn.authMode === (own ? "individual" : "shared");
  // A large spec picks its operations, until the user imports another spec.
  const picker =
    found?.shape === "openapi" &&
    found.needsPicker &&
    rest.document === found.view.openapi_document
      ? found
      : null;

  async function probeMcp(
    target: string | null,
    signal: AbortSignal
  ): Promise<UrlProbeOutcome<Checked>> {
    if (!target) return { error: t("mcp.url.error") };
    const [probe] = await Promise.all([
      probeServer(target, signal),
      revealed ? recheckPause() : null,
    ]);
    // Nothing to set up at a server that Onyx cannot reach: the user fixes
    // the URL.
    if (probe.kind === "unreachable")
      return { error: t("mcp.probe.unreachable") };
    return {
      result: {
        found: { shape: "mcp_server", probe },
        url: target,
        file: null,
      },
    };
  }

  async function detectCustomApi(
    apiUrl: string | null,
    specFile: SpecFile | null
  ): Promise<UrlProbeOutcome<Checked>> {
    setSkippedAll([]);
    if (!apiUrl && !specFile) return { error: t("api.url.error") };
    let detected: DetectedApi | null;
    try {
      [detected] = await Promise.all([
        detectApi(apiUrl, specFile),
        revealed ? recheckPause() : null,
      ]);
    } catch (error) {
      // 413: the spec or schema is over the size limit.
      return {
        error:
          isNotThisKind(error) ||
          (error instanceof FetchError && error.status === 413)
            ? t("api.specError", { detail: error.message })
            : t("api.checkFailed"),
      };
    }
    if (!detected) return { error: t("api.url.needed") };
    if (detected.shape === "openapi" && detected.view.endpoints.length === 0) {
      setSkippedAll(detected.view.skipped);
      return { error: t("api.noActions") };
    }
    const stop =
      detected.shape === "rest" ? detected.warning?.reason : undefined;
    if (stop === "notFound" || stop === "unreachable") {
      setByHand(detected);
      return {
        error: t(
          stop === "notFound" ? "detected.notFound" : "detected.unreachable"
        ),
      };
    }
    return { result: { found: detected, url: apiUrl, file: specFile } };
  }

  function enterSetup(next: Checked) {
    // A check again of the same server or API keeps what the user changed
    // for it, and the key that the user typed.
    const same =
      checked !== null &&
      checked.url === next.url &&
      checked.file === next.file &&
      checked.found.shape === next.found.shape;
    if (!same) {
      setTransportDraft(null);
      setRestDraft(null);
      setGraphqlDraft(null);
      setOperationsDraft(null);
      setImportError(null);
      setApiKey((key) => key + 1);
      clearKey();
      // A client secret is for the server that it was made for, as a key is.
      setSignInDraft((draft) => draft && { ...draft, clientSecret: "" });
    }
    setChecked(next);
    setByHand(null);
    setError(null);
    setShowErrors(false);
    setLineErrors([]);
  }

  function config(schema: GraphQLConfig | null): IntegrationConfig | null {
    switch (found?.shape) {
      case undefined:
        return null;
      case "mcp_server":
        return checked?.url
          ? { shape: "mcp_server", server_url: checked.url, transport }
          : null;
      case "openapi":
      case "rest": {
        const base = restBaseUrl(rest.baseUrl);
        const lines = rest.endpoints.split("\n");
        if (!base) return null;
        if (picker) {
          return operations.size > 0
            ? {
                shape: "openapi",
                openapi_document: rest.document,
                base_url: base,
                endpoints: picker.view.endpoints,
                operations: [...operations],
              }
            : null;
        }
        return lines.some((line) => line.trim())
          ? {
              shape: "openapi",
              openapi_document: rest.document,
              base_url: base,
              endpoints: lines,
              operations: null,
            }
          : null;
      }
      case "graphql": {
        const endpoint = schema && normalizedUrl(schema.endpoint_url);
        return endpoint && schema.graphql_schema.trim()
          ? { ...schema, endpoint_url: endpoint }
          : null;
      }
    }
  }

  function continueToSetup() {
    if (!name.trim()) {
      showFirstError();
      return;
    }
    setShowErrors(false);
    setSetupShown(true);
  }
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- moves DOM focus to the first sign-in field after setup opens
  useEffect(() => {
    if (setupShown)
      signInRef.current
        ?.querySelector<HTMLElement>("input, textarea, button:not(:disabled)")
        ?.focus({ preventScroll: true });
  }, [setupShown]);

  function showFirstError() {
    flushSync(() => setShowErrors(true));
    revealFirstError(bodyRef.current);
  }

  // A GraphQL API with no schema yet loads it with the shared key on Add:
  // one that refused introspection with no key, or answered it with an
  // error.
  const loadsWithKey =
    found?.shape === "graphql" &&
    graphql !== null &&
    !graphql.graphql_schema &&
    (found.needsKey || (found.apiError !== null && needsKeys));

  async function add() {
    setError(null);
    setKeyRefused(false);
    const missingKey = needsKeys && keys.some((key) => !keyValues[key]?.trim());
    if (
      !name.trim() ||
      signInErrors(signIn).length > 0 ||
      missingKey ||
      (!loadsWithKey && !config(graphql))
    ) {
      showFirstError();
      return;
    }
    setBusy(true);
    setLineErrors([]);
    try {
      let schema = graphql;
      // Only an API key loads a schema, so no sign-in tab waits on it.
      if (loadsWithKey) {
        schema = await schemaWithKey();
        if (!schema) return setBusy(false);
      }
      const body = config(schema);
      if (!body) {
        showFirstError();
        return setBusy(false);
      }
      const typedKeys = needsKeys
        ? Object.fromEntries(keys.map((key) => [key, keyValues[key] ?? ""]))
        : null;
      await finishCreate({
        own,
        signIn,
        returnTo: prefill?.returnTo,
        access: audience,
        request: {
          name: name.trim(),
          description: integrationDescription.trim() || null,
          ...signInPayload(signIn),
          config: body,
          organization_fields: own ? null : typedKeys,
          user_fields: own ? typedKeys : null,
        },
      });
    } catch (error) {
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
  async function schemaWithKey(): Promise<GraphQLConfig | null> {
    const endpoint = graphql && normalizedUrl(graphql.endpoint_url);
    const headerTemplate = signInPayload(signIn).header_template;
    if (!endpoint || !headerTemplate || !needsKeys) {
      showFirstError();
      return null;
    }
    try {
      const loaded = await introspectGraphQL(endpoint, {
        header_template: headerTemplate,
        fields: keyValues,
      });
      setGraphqlDraft(loaded);
      return loaded;
    } catch (failure) {
      if (isCredentialRefusal(failure)) setKeyRefused(true);
      else
        setError(fetchErrorDetail(failure) ?? t("graphql.introspect.failed"));
      return null;
    }
  }

  const checking = urlCheck.state === "checking";
  const canContinue =
    !busy && !readingFile && !(flow === "api" && fileError !== null);
  // The spec controls change the inputs of the next check, so they turn off
  // while the sections can change.
  const specLocked = readingFile || busy || checking || ready;
  const urlRow = (
    <InputVertical
      title={t(`${urlKey}.title`)}
      description={flow === "mcp_server" ? undefined : t("api.url.description")}
    >
      <Section flexDirection="row" alignItems="start" gap={2} height="auto">
        <Section alignItems="stretch" height="auto" grow={1} basis={0}>
          <IntegrationUrlInput
            {...urlCheck.inputProps}
            label={t(`${urlKey}.title`)}
            placeholder={t(`${urlKey}.placeholder`)}
            onChange={(value) => {
              urlCheck.inputProps.onChange(value);
              setByHand(null);
            }}
            onCheck={() => {
              if (canContinue) urlCheck.inputProps.onCheck();
            }}
            disabled={busy}
          />
        </Section>
        {!revealed && (
          <Button
            disabled={!canContinue || checking}
            onClick={() => void urlCheck.check()}
          >
            {t("continue")}
          </Button>
        )}
      </Section>
    </InputVertical>
  );
  // How to go on without the URL: a spec file, or the endpoints by hand.
  const apiRows = flow === "api" && (
    <>
      <Section
        flexDirection="row"
        justifyContent="start"
        alignItems="center"
        gap={1}
        height="auto"
      >
        {byHand && (
          <Button
            size="sm"
            prominence="tertiary"
            icon={SvgPlus}
            onClick={() =>
              void urlCheck.check(async (target) => ({
                result: { found: byHand, url: target, file },
              }))
            }
          >
            {t("detected.addByHand")}
          </Button>
        )}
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
            disabled={specLocked}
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
                  const spec = { name: picked.name, text };
                  setFile(spec);
                  setByHand(null);
                  // A picked spec is checked at once, with the URL.
                  void urlCheck.check((target) =>
                    detectCustomApi(target, spec)
                  );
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
            disabled={specLocked}
            onClick={() => {
              setFile(null);
              setFileError(null);
            }}
          />
        )}
      </Section>
      {fileError && <InputErrorText type="error">{fileError}</InputErrorText>}
      {urlCheck.error !== null && <SkippedOperations lines={skippedAll} />}
    </>
  );

  const apiWarning =
    found?.shape === "rest"
      ? found.warning === null
        ? undefined
        : found.warning.reason === "notFound"
          ? t("detected.restNotFound")
          : found.warning.reason === "tooLarge"
            ? t("detected.restTooLarge", { detail: found.warning.detail })
            : found.warning.blocked
              ? t("detected.restBlocked", { detail: found.warning.detail })
              : t("detected.restUnreachable")
      : found?.shape === "graphql" && !graphql?.graphql_schema
        ? (found.apiError ??
          (found.needsKey ? t("detected.graphqlNeedsKey") : undefined))
        : undefined;
  // The URL that Onyx guessed shows a warning until the user edits it.
  const guessedBaseUrl =
    found?.shape === "openapi" &&
    found.baseUrlGuessed &&
    rest.baseUrl === found.view.base_url;
  const apiCard = found && found.shape !== "mcp_server" && (
    <DetailSection
      title={
        found.shape === "graphql"
          ? t("graphql.schema.title")
          : t("rest.endpoints.title")
      }
    >
      {apiWarning && (
        <MessageCard
          variant="warning"
          title={apiWarning}
          rightChildren={
            found.shape === "graphql" &&
            found.apiError !== null && (
              <Button
                size="sm"
                prominence="secondary"
                disabled={busy}
                onClick={() =>
                  void urlCheck.check((target) =>
                    detectCustomApi(
                      normalizedUrl(graphql?.endpoint_url ?? "") || target,
                      file
                    )
                  )
                }
              >
                {t("detected.tryAgain")}
              </Button>
            )
          }
        />
      )}
      {found.shape === "rest" && found.warning === null && (
        <MessageCard variant="info" title={t("detected.rest")} />
      )}
      {found.shape === "graphql" && graphql ? (
        <GraphQLFields
          key={apiKey}
          draft={graphql}
          onChange={(next) => {
            // The key of one API must not go to another.
            if (
              normalizedUrl(next.endpoint_url) !==
              normalizedUrl(graphql.endpoint_url)
            )
              clearKey();
            setGraphqlDraft(next);
          }}
          showErrors={showErrors && ready}
          disabled={busy || loadingSchema}
          onLoadingChange={setLoadingSchema}
          importError={importError}
          onImportErrorChange={setImportError}
          missingSchemaError={
            // The key typed with the add loads the schema on Add.
            loadsWithKey && needsKeys
              ? null
              : !found.needsKey
                ? undefined
                : own
                  ? t("graphql.schema.needsOwnKey")
                  : // Each user's own key gives no key field here.
                    signIn.authMode === "individual" &&
                      signIn.authMethod === "api_key"
                    ? t("graphql.schema.needsSharedKey", {
                        option: signInCopy("account.option", {
                          account: "api_shared",
                        }),
                      })
                    : t("graphql.schema.needsKey")
          }
        />
      ) : (
        <RestEndpointFields
          key={apiKey}
          draft={rest}
          onChange={(next) => {
            // The key of one API must not go to another.
            if (restBaseUrl(next.baseUrl) !== restBaseUrl(rest.baseUrl))
              clearKey();
            setRestDraft(next);
            setLineErrors([]);
          }}
          lineErrors={lineErrors}
          showErrors={showErrors && ready}
          endpointsRequired
          disabled={busy || loadingSchema}
          onImportingChange={setLoadingSchema}
          importError={importError}
          onImportErrorChange={setImportError}
          baseUrlWarning={
            guessedBaseUrl ? t("rest.baseUrl.guessed") : undefined
          }
          initialSkipped={found.shape === "openapi" ? found.view.skipped : []}
          spec={
            found.shape === "openapi"
              ? (checked?.file?.name ??
                found.view.spec_url ??
                checked?.url ??
                undefined)
              : undefined
          }
          endpoints={
            picker && (
              <Section gap={1} alignItems="stretch" height="auto">
                <OperationPicker
                  lines={picker.view.endpoints}
                  keys={picker.view.operation_keys ?? []}
                  selected={operations}
                  onSelectedChange={setOperationsDraft}
                  busy={busy}
                />
                {showErrors && operations.size === 0 && (
                  <InputErrorText type="error">
                    {t("rest.endpoints.selectRequired")}
                  </InputErrorText>
                )}
              </Section>
            )
          }
        />
      )}
    </DetailSection>
  );

  // Customize adds the user's own integration: the page says who can use it.
  const description = own
    ? t("personalDescription", { flow, share: canShare ? "yes" : "no" })
    : t(`modal.${flow}.description`);
  const atCap = salesHandoffParts(
    capsT(flow === "mcp_server" ? "mcpServersTooltip" : "customApisTooltip"),
    capHandoff
  );
  const advancedTransport = flow === "mcp_server" ? transport : null;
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
    <Section ref={bodyRef} gap={2} alignItems="stretch" height="auto">
      {prefill && normalizedUrl(url) === normalizedUrl(prefill.serverUrl) && (
        <UseExistingSuggestion
          serverName={prefill.name}
          serverUrl={prefill.serverUrl}
          onLinked={() =>
            prefill.returnTo ? navigation.go(prefill.returnTo) : onClose()
          }
        />
      )}
      <IntegrationIdentitySection
        icon={integrationLogo({
          name,
          shape,
          server_url:
            shape === "mcp_server"
              ? url
              : shape === "graphql"
                ? (graphql?.endpoint_url ?? "")
                : rest.baseUrl,
        })}
        name={name}
        onNameChange={setNameDraft}
        description={integrationDescription}
        onDescriptionChange={setDescriptionDraft}
        showErrors={showErrors && ready}
        disabled={busy || !ready}
        revealed={revealed}
        onNameEnter={setupShown ? undefined : continueToSetup}
        footer={
          !setupShown && (
            <Button disabled={busy || !ready} onClick={continueToSetup}>
              {t("continue")}
            </Button>
          )
        }
      >
        {urlRow}
        {apiRows}
      </IntegrationIdentitySection>
      {ready && flow === "mcp_server" && <CatalogSuggestion serverUrl={url} />}
      {setupShown && (
        <ReadOnlyRegion readOnly={!ready} tooltip={t("locked")}>
          <Section gap={4} alignItems="stretch" height="auto">
            {apiCard && (
              <Presence from="below" grow delay={REVEAL_STAGGER_MS}>
                {apiCard}
              </Presence>
            )}
            <Presence from="below" grow delay={2 * REVEAL_STAGGER_MS}>
              <IntegrationSignInSection
                ref={signInRef}
                draft={signIn}
                onChange={(draft) => {
                  setSignInDraft(draft);
                  setError(null);
                  setKeyRefused(false);
                }}
                shape={shape}
                showErrors={showErrors && ready}
                disabled={busy}
                keyValues={needsKeys ? keyValues : undefined}
                probe={
                  ready && found?.shape === "mcp_server"
                    ? found.probe
                    : undefined
                }
                detected={
                  found?.shape === "openapi" && found.view.detected_sign_in
                    ? found.view.detected_sign_in.auth_method === "api_key"
                      ? "api_key"
                      : "oauth"
                    : undefined
                }
                cannotAdd={!canAdd}
                onKeyValuesChange={(values) => {
                  setKeyValues(values);
                  setError(null);
                  setKeyRefused(false);
                }}
                keyError={keyRefused ? signInCopy("keyRefused") : undefined}
                error={error ?? undefined}
                personal={own}
              />
            </Presence>
            {showAudience && (
              <Presence from="below" grow delay={3 * REVEAL_STAGGER_MS}>
                <IntegrationAccessSection
                  create={{
                    name: name.trim(),
                    canSetCompanyAccess: isGlobalHolder,
                    signIn,
                    draft: audience,
                    onChange: setAudience,
                    disabled: busy,
                  }}
                />
              </Presence>
            )}
            {advancedFields(signIn, advancedTransport) && (
              <Presence from="below" grow delay={4 * REVEAL_STAGGER_MS}>
                <IntegrationAdvancedSection
                  signIn={signIn}
                  onSignInChange={(draft) => {
                    setSignInDraft(draft);
                    setError(null);
                  }}
                  transport={advancedTransport}
                  onTransportChange={setTransportDraft}
                  serverAuthentication={
                    ready &&
                    found?.shape === "mcp_server" &&
                    found.probe.kind === "oauth"
                      ? found.probe.discovery.token_endpoint_auth_method
                      : null
                  }
                  disabled={busy}
                />
              </Presence>
            )}
          </Section>
        </ReadOnlyRegion>
      )}
      <UnsavedChangesModal
        open={unsavedChanges.confirmationOpen}
        onCancel={unsavedChanges.cancelLeave}
        onDiscard={unsavedChanges.discardAndLeave}
      />
    </Section>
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
        <Button
          prominence="secondary"
          disabled={busy}
          onClick={() => unsavedChanges.requestLeave(onClose)}
        >
          {t("cancel")}
        </Button>
      }
      submit={
        // Add shows once the whole setup shows.
        setupShown ? (
          <Button
            disabled={busy || loadingSchema || importError !== null || !ready}
            onClick={() => void add()}
          >
            {busy ? t("adding") : t("submit")}
          </Button>
        ) : undefined
      }
    />
  );
  return (
    <CreatePage
      trail={[listCrumb]}
      canLeave={() => !busy}
      parts={{
        title: t(`modal.${flow}.title`),
        description,
        body,
        footer,
      }}
    />
  );
}
