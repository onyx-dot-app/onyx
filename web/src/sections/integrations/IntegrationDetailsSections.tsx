"use client";

import { useEffect, useRef, useState } from "react";
import isEqual from "lodash/isEqual";
import { useTranslations } from "next-intl";
import { Button, InputTextArea, Text, TextButton } from "@opal/components";
import {
  ConfirmationModalLayout,
  InputErrorText,
  Section,
  toast,
} from "@opal/layouts";
import { SvgAlertTriangle } from "@opal/icons";
import { FetchError, fetchErrorDetail } from "@/lib/fetcher";
import { useSaveIntegration } from "@/lib/integrations/hooks";
import type {
  AdminIntegrationDetail,
  EndpointLineError,
  GraphQLConfig,
  IntegrationConfig,
  IntegrationUpdate,
} from "@/lib/integrations/types";
import useUnsavedChangesGuard from "@/hooks/useUnsavedChangesGuard";
import UnsavedChangesModal from "@/sections/modals/UnsavedChangesModal";
import DetailSection, {
  DetailSectionRow,
} from "@/sections/customize/DetailSection";
import IntegrationUrlInput from "@/sections/integrations/IntegrationUrlInput";
import { remoteTransport } from "@/sections/integrations/IntegrationAdvancedSection";
import { useIntegrationUrlCheck } from "@/sections/integrations/useIntegrationUrlCheck";
import GraphQLFields from "@/sections/integrations/GraphQLFields";
import { restBaseUrl } from "@/sections/integrations/detectApi";
import RestEndpointFields, {
  restDraftFrom,
  type RestDraft,
} from "@/sections/integrations/RestEndpointFields";
import {
  normalizedUrl,
  probeServer,
  reconnectsAfterChange,
} from "@/sections/integrations/signIn";

interface IntegrationDetailsSectionsProps {
  integration: AdminIntegrationDetail;
  /** The user's own private integration, saved through the member routes. */
  own: boolean;
}

/** Where the integration is and what it does, edited in place: the server
 * URL of a custom MCP server and the description, then for an API its
 * endpoints or schema. Each part saves by itself. */
export default function IntegrationDetailsSections({
  integration,
  own,
}: IntegrationDetailsSectionsProps) {
  const t = useTranslations("admin.integrations.detail.overview");
  const configurationCopy = useTranslations(
    "admin.integrations.detail.configuration"
  );
  const addCopy = useTranslations("admin.integrations.add");
  const detailCopy = useTranslations("customize.detail");
  const save = useSaveIntegration(integration.id, own);
  const canEdit = own || integration.can_manage;
  const { config } = integration;
  const [busy, setBusy] = useState(false);
  // A save that makes users connect again waits until the user confirms.
  const [confirming, setConfirming] = useState<
    | { part: "url"; answer: (confirmed: boolean) => void }
    | { part: "endpoints" }
    | null
  >(null);

  const savedUrl =
    config.shape === "mcp_server" && !config.catalog_key
      ? config.server_url
      : null;
  // A new key mounts the URL field again at the saved URL.
  const [urlFieldKey, setUrlFieldKey] = useState(0);

  // Each draft is null until the user edits, so the saved value shows and a
  // refetch shows another admin's change. A save sets it back to null.
  const [descriptionDraft, setDescriptionDraft] = useState<string | null>(null);
  const [descriptionError, setDescriptionError] = useState<string | null>(null);
  const editingDescription = descriptionDraft !== null;
  const descriptionField = useRef<HTMLTextAreaElement>(null);
  const descriptionChanged =
    editingDescription &&
    (descriptionDraft.trim() || null) !==
      (integration.description?.trim() || null);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- moves DOM focus into the description field when editing starts
  useEffect(() => {
    if (editingDescription) descriptionField.current?.focus();
  }, [editingDescription]);
  function closeDescription() {
    setDescriptionDraft(null);
    setDescriptionError(null);
  }

  const savedRest =
    config.shape === "openapi"
      ? restDraftFrom(config)
      : { document: null, baseUrl: "", endpoints: "" };
  const [restDraft, setRestDraft] = useState<RestDraft | null>(null);
  const rest = restDraft ?? savedRest;
  const endpointsRequired = savedRest.endpoints.trim() !== "";
  const [graphqlDraft, setGraphqlDraft] = useState<GraphQLConfig | null>(null);
  const graphql = graphqlDraft ?? (config.shape === "graphql" ? config : null);
  const [lineErrors, setLineErrors] = useState<EndpointLineError[]>([]);
  const [showErrors, setShowErrors] = useState(false);
  // A schema import or introspection in flight; Save waits for it.
  const [loadingSchema, setLoadingSchema] = useState(false);
  // A refused or failed import; Save would keep the old spec, so it waits.
  const [importError, setImportError] = useState<string | null>(null);
  // Cancel mounts the endpoint fields again, so their own state, such as a
  // refused upload, goes with the draft.
  const [endpointsKey, setEndpointsKey] = useState(0);

  /** The new config of the endpoints: undefined with no change, null when
   * a required field is missing. */
  function endpointsConfig(): IntegrationConfig | null | undefined {
    if (config.shape === "graphql") {
      if (!graphql) return undefined;
      if (!graphql.endpoint_url.trim() || !graphql.graphql_schema.trim())
        return null;
      const next = { ...graphql, endpoint_url: graphql.endpoint_url.trim() };
      return isEqual(next, config) ? undefined : next;
    }
    if (config.shape !== "openapi" || isEqual(rest, savedRest))
      return undefined;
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
  const endpointsChanged = endpointsConfig() !== undefined;

  const unsavedChanges = useUnsavedChangesGuard({
    isDirty: descriptionChanged || endpointsChanged,
  });

  const reconnects = reconnectsAfterChange(integration, own);

  /** Saves one part and shows `saved` in a toast. Resolves to the reason
   * of a failed save, or null. */
  async function savePart(
    update: IntegrationUpdate,
    saved: string
  ): Promise<string | null> {
    setBusy(true);
    setLineErrors([]);
    try {
      await save(update);
      toast.success(saved);
      return null;
    } catch (error) {
      if (error instanceof FetchError)
        setLineErrors(error.info?.line_errors ?? []);
      return fetchErrorDetail(error) ?? configurationCopy("saveFailed");
    } finally {
      setBusy(false);
    }
  }

  /** Saves a URL that passed its check, once the user confirms a change
   * that makes users connect again. Resolves to the error the field shows,
   * or to nothing once saved. */
  async function saveUrl(url: string): Promise<string | void> {
    if (config.shape !== "mcp_server") return;
    if (reconnects !== null) {
      const confirmed = await new Promise<boolean>((answer) =>
        setConfirming({ part: "url", answer })
      );
      setConfirming(null);
      if (!confirmed) {
        setUrlFieldKey((key) => key + 1);
        return "";
      }
    }
    const error = await savePart(
      {
        config: {
          shape: "mcp_server",
          server_url: url,
          // An integration server is remote, so its transport is never STDIO.
          transport: remoteTransport(config.transport),
        },
      },
      t("urlSaved")
    );
    return error ?? undefined;
  }

  async function saveDescription() {
    if (descriptionDraft === null) return;
    const error = await savePart(
      { description: descriptionDraft.trim() || null },
      configurationCopy("saved", { part: "details" })
    );
    if (error === null) closeDescription();
    else setDescriptionError(error);
  }

  async function saveEndpoints(confirmed = false) {
    const next = endpointsConfig();
    if (next === null) {
      setShowErrors(true);
      return;
    }
    if (!next) return;
    const destinationChanged =
      next.shape === "graphql"
        ? config.shape === "graphql" &&
          next.endpoint_url !== config.endpoint_url
        : next.shape === "openapi" &&
          config.shape === "openapi" &&
          next.base_url !== config.base_url;
    if (destinationChanged && reconnects !== null && !confirmed) {
      setConfirming({ part: "endpoints" });
      return;
    }
    setConfirming(null);
    const error = await savePart(
      { config: next },
      configurationCopy("saved", { part: "other" })
    );
    if (error === null) {
      setRestDraft(null);
      setGraphqlDraft(null);
      setShowErrors(false);
    } else toast.error(error);
  }

  function cancelEndpoints() {
    setRestDraft(null);
    setGraphqlDraft(null);
    setShowErrors(false);
    setLineErrors([]);
    setImportError(null);
    setLoadingSchema(false);
    setEndpointsKey(endpointsKey + 1);
  }

  const disabled = busy || !canEdit;

  return (
    <>
      <DetailSection title={addCopy("details.title")}>
        {savedUrl !== null && (
          <DetailSectionRow label={addCopy("mcp.url.title")}>
            {!canEdit ? (
              <Text as="p" font="main-ui-body" color="text-04">
                {savedUrl}
              </Text>
            ) : (
              <ServerUrlField
                key={`${savedUrl}#${urlFieldKey}`}
                savedUrl={savedUrl}
                disabled={busy}
                onSave={saveUrl}
              />
            )}
          </DetailSectionRow>
        )}
        <DetailSectionRow
          label={addCopy("description.title")}
          edit={
            canEdit && !editingDescription
              ? {
                  label: t("editDescription"),
                  onClick: () =>
                    setDescriptionDraft(integration.description ?? ""),
                }
              : undefined
          }
        >
          {editingDescription ? (
            <>
              <InputTextArea
                ref={descriptionField}
                aria-label={addCopy("description.title")}
                placeholder={addCopy("description.placeholder")}
                rows={3}
                value={descriptionDraft}
                variant={
                  busy
                    ? "disabled"
                    : descriptionError !== null
                      ? "error"
                      : "primary"
                }
                onChange={(event) => {
                  setDescriptionDraft(event.target.value);
                  setDescriptionError(null);
                }}
                onKeyDown={(event) => {
                  if (event.key === "Escape") closeDescription();
                }}
              />
              {descriptionError !== null && (
                <InputErrorText>{descriptionError}</InputErrorText>
              )}
              <Section
                flexDirection="row"
                justifyContent="end"
                gap={2}
                height="auto"
              >
                <Button
                  prominence="secondary"
                  disabled={busy}
                  onClick={closeDescription}
                >
                  {addCopy("cancel")}
                </Button>
                <Button
                  disabled={busy || !descriptionChanged}
                  aria-label={configurationCopy("saveLabel", {
                    card: "description",
                  })}
                  onClick={() => void saveDescription()}
                >
                  {busy
                    ? configurationCopy("saving")
                    : configurationCopy("save")}
                </Button>
              </Section>
            </>
          ) : integration.description ? (
            <Text as="p" font="main-ui-body" color="text-04">
              {integration.description}
            </Text>
          ) : canEdit ? (
            <TextButton onClick={() => setDescriptionDraft("")}>
              {t("addDescription")}
            </TextButton>
          ) : (
            <Text as="p" font="main-ui-body" color="text-03">
              {detailCopy("noDescription")}
            </Text>
          )}
        </DetailSectionRow>
      </DetailSection>
      {config.shape !== "mcp_server" && (
        <DetailSection
          title={t("endpoints", { shape: config.shape })}
          save={
            canEdit
              ? {
                  dirty: endpointsChanged,
                  busy,
                  blocked: loadingSchema || importError !== null,
                  label: configurationCopy("saveLabel", { card: "endpoints" }),
                  onSave: () => void saveEndpoints(),
                  onCancel: cancelEndpoints,
                }
              : undefined
          }
        >
          {graphql ? (
            <GraphQLFields
              key={endpointsKey}
              draft={graphql}
              onChange={setGraphqlDraft}
              showErrors={showErrors}
              disabled={disabled || loadingSchema}
              onLoadingChange={setLoadingSchema}
              importError={importError}
              onImportErrorChange={setImportError}
            />
          ) : (
            <RestEndpointFields
              key={endpointsKey}
              draft={rest}
              onChange={(next) => {
                setRestDraft(next);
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
        </DetailSection>
      )}
      {confirming !== null && (
        <ConfirmationModalLayout
          icon={SvgAlertTriangle}
          color="warning"
          title={t("urlConfirm.title", { shape: config.shape })}
          onClose={
            busy
              ? undefined
              : () =>
                  confirming.part === "url"
                    ? confirming.answer(false)
                    : setConfirming(null)
          }
          submit={
            <Button
              disabled={busy}
              onClick={() =>
                confirming.part === "url"
                  ? confirming.answer(true)
                  : void saveEndpoints(true)
              }
            >
              {t("urlConfirm.submit", { shape: config.shape })}
            </Button>
          }
        >
          {t("urlConfirm.description", {
            name: integration.name,
            who: reconnects ?? "users",
          })}
        </ConfirmationModalLayout>
      )}
      <UnsavedChangesModal
        open={unsavedChanges.confirmationOpen}
        onCancel={unsavedChanges.cancelLeave}
        onDiscard={unsavedChanges.discardAndLeave}
      />
    </>
  );
}

interface ServerUrlFieldProps {
  savedUrl: string;
  disabled: boolean;
  /** Saves a changed URL that passed its check. Resolves to the error the
   * field shows ("" for none), or to nothing once saved. */
  onSave: (url: string) => Promise<string | void>;
}

/** The server URL, which saves when its check passes: on Enter, or when the
 * field loses focus with a change. Its own component, so a key mounts it
 * again at the saved URL. */
function ServerUrlField({ savedUrl, disabled, onSave }: ServerUrlFieldProps) {
  const addCopy = useTranslations("admin.integrations.add");
  const saved = normalizedUrl(savedUrl);
  const urlCheck = useIntegrationUrlCheck<null>({
    initialUrl: savedUrl,
    probe: async (url, signal) => {
      if (url === null) return { error: addCopy("mcp.url.error") };
      // The saved URL is no change, so it needs no check.
      if (url === saved) return { result: null };
      const probe = await probeServer(url, signal);
      return probe.kind === "unreachable"
        ? { error: addCopy("mcp.probe.unreachable") }
        : { result: null };
    },
    onPassed: (url) =>
      url === null || url === saved ? undefined : onSave(url),
    invalidError: addCopy("mcp.url.error"),
  });
  return (
    <IntegrationUrlInput
      {...urlCheck.inputProps}
      disabled={disabled}
      label={addCopy("mcp.url.title")}
      placeholder={addCopy("mcp.url.placeholder")}
    />
  );
}
