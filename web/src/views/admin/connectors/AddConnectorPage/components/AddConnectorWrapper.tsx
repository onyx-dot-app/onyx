"use client";

import { useNavigation, useSearchParams } from "@opal/navigation";
import {
  type ReactNode,
  useCallback,
  useEffect,
  useRef,
  useState,
  useMemo,
} from "react";
import {
  getSourceDisplayName,
  getSourceDocLink,
  getSourceMetadata,
  isSourceAvailable,
  isValidSource,
  connectorConfigFromForm,
  connectorFormControlFieldNames,
  createConnectorInitialValues,
  createConnectorValidationSchema,
  credentialBoundFieldNames,
  isLoadState,
  splitCredentialBoundFields,
} from "@/lib/connectors/utils";
import { Formik, getIn } from "formik";
import * as Yup from "yup";
import { useTranslations } from "next-intl";
import { PageLoader, IconLoader } from "@opal/loaders";
import {
  IllustrationContent,
  PageCenter,
  Section,
  SettingsLayouts,
  StickyBox,
  toast,
  useToastFromQuery,
} from "@opal/layouts";
import { SvgPlugBroken } from "@opal/illustrations";
import { escapeMarkdown, markdown } from "@opal/utils";
import { Button, Divider, MessageCard, useCreateModal } from "@opal/components";
import { capReached as capReachedFor } from "@/lib/playground/caps";
import {
  refreshPlaygroundCaps,
  usePlaygroundCaps,
} from "@/lib/playground/hooks";
import PlaygroundCapsNotice from "@/lib/playground/PlaygroundCapsNotice";
import { SvgAlertCircle, SvgArrowExchange } from "@opal/icons";
import { Disabled } from "@opal/core";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { AccessType, Permission } from "@/lib/types";
import { useTierAtLeast } from "@/lib/tiers/hooks";
import { Tier } from "@/lib/tiers/types";
import { Logo } from "@/lib/app/components";
import {
  createConnectorWithCredential,
  credentialPairMetadata,
} from "@/lib/credentials/svc";
import {
  readCreatedCCPairId,
  submitFiles,
  submitGoogleSite,
} from "@/lib/connectors/svc";
import {
  useBindingGateMessage,
  type UseBoundFieldsGateResult,
} from "@/lib/connectors/hooks";
import type { ConfigurableSources } from "@/lib/connectors/types/source";
import {
  credentialMatchesBoundFields,
  getCredentialSpec,
  isDraftCredential,
  toCredentialRef,
  toCredentialRequest,
} from "@/lib/credentials/utils";
import type {
  Credential,
  CredentialRef,
  CredentialValues,
  DraftCredential,
} from "@/lib/credentials/types";
import {
  credentialFieldValues,
  withCredentialConfig,
} from "@/lib/connectors/checks/formState";
import {
  MAX_PRUNE_FREQ_HOURS,
  MAX_REFRESH_FREQ_MINUTES,
  MIN_REFRESH_FREQ_MINUTES,
  MIN_SCHEDULE_HOURS,
  useConnectorConfiguration,
} from "@/lib/connectors/connectors";
import type {
  ConnectionConfiguration,
  Connector,
  ConnectorBase,
} from "@/lib/connectors/types";
import { useSettings } from "@/lib/settings/hooks";
import {
  useCredentialFieldCopy,
  useCredentialLoad,
  useResetSavedDraftCredential,
  useSavedDraftCredential,
  refreshSourceCredentials,
} from "@/lib/credentials/hooks";
import {
  NEW_ACCOUNT_FIELD,
  SAVED_ACCOUNT_FIELD,
  SAVED_ACCOUNT_KEY_FIELD,
  initialNewAccountValues,
  newAccountKeyOf,
  newAccountSchema,
  typedAccountSpec,
  type NewAccountValues,
  typedDraft,
  type NewAccountSchema,
} from "@/views/admin/connectors/AddConnectorPage/newAccount";
import { deleteConnector } from "@/lib/connector";
import { type FormikErrorTree, firstFormikError } from "@/lib/formikErrors";
import {
  SYNC_RESTRICTED_ACCESS_TYPE,
  toManageAccess,
  toWireAccess,
} from "@/lib/connectors/accessType";
import { FederatedConnectorForm } from "@/components/admin/federated/FederatedConnectorForm";
import AuthenticationAccountSection from "@/views/admin/connectors/AddConnectorPage/sections/AuthenticationAccountSection";
import ConnectorContentSection from "@/views/admin/connectors/AddConnectorPage/sections/ConnectorContentSection";
import { visibleConnectorFields } from "@/views/admin/connectors/AddConnectorPage/form/ConnectorConfigFields";
import ConnectorSettingsSection from "@/views/admin/connectors/AddConnectorPage/sections/ConnectorSettingsSection";
import ScheduleSection from "@/views/admin/connectors/AddConnectorPage/sections/ScheduleSection";
import EditFileLocations from "@/views/admin/connectors/AddConnectorPage/form/EditFileLocations";
import {
  ConnectorCheckActionsProvider,
  type ConnectorCheckActions,
} from "@/views/admin/connectors/AddConnectorPage/form/checkActions";
import CredentialBoundFields from "@/views/admin/connectors/AddConnectorPage/form/CredentialBoundFields";
import { BoundFieldsGate } from "@/views/admin/connectors/AddConnectorPage/form/BoundFieldsGate";
import {
  useConnectorChecks,
  useResetConnectorChecks,
} from "@/lib/connectors/checks/hooks";
import type {
  ConnectorEditPlanResponse,
  ConnectorEditProposal,
  ConnectorEditTarget,
} from "@/lib/connectors/edit/types";
import {
  buildEditProposal,
  editInitialValues,
  type ConnectorFormValues,
} from "@/lib/connectors/edit/prefill";
import {
  applyConnectorEdit,
  planConnectorEdit,
} from "@/lib/connectors/edit/svc";
import EditPlanModal from "@/views/admin/connectors/EditConnectorPage/EditPlanModal";
import { resolveAccessType } from "@/views/admin/connectors/AddConnectorPage/components/DocumentAccessField";
import FailedChecksAdvisoryModal from "@/views/admin/connectors/AddConnectorPage/components/FailedChecksAdvisoryModal";

const BASE_CONNECTOR_URL = "/api/manage/admin/connector";
const CONNECTOR_CREATION_TIMEOUT_MS = 10000; // ~10 seconds is reasonable for longer connector validation

interface ConnectorChecksGates {
  /** Every required check passed for the current form: Create may run. */
  createReady: boolean;
  /** How many non-required checks failed: Create warns of them first. */
  optionalFailedCount: number;
  /** The source has checks of its own, so they can run on a schedule. */
  hasNamedChecks: boolean;
}

interface ConnectorChecksGateProps {
  source: ConfigurableSources;
  credential: CredentialRef | null;
  /** The same account's values, for the config that follows from it. */
  credentialValues: CredentialValues | null;
  /** Set when the form edits this pair: the checks are dry runs of it. */
  ccPairId: number | null;
  children: (gates: ConnectorChecksGates) => ReactNode;
}

/**
 * Gives the form the capability checks' gates and failed-check count. The
 * hook needs the Formik context, which the form's render function sits
 * inside but cannot call hooks in.
 */
function ConnectorChecksGate({
  source,
  credential,
  credentialValues,
  ccPairId,
  children,
}: ConnectorChecksGateProps) {
  const { createReady, results, plan, runCheck } = useConnectorChecks({
    source,
    credential,
    credentialValues,
    ccPairId,
  });
  const optionalFailedCount: number = results.filter(
    (result) => result.status === "failed" && !result.required
  ).length;
  const hasNamedChecks: boolean =
    plan?.checks.some((check) => !check.is_fallback) ?? false;
  // A field (e.g. Confluence's CQL query) can run its check from the form.
  const actions: ConnectorCheckActions = useMemo(
    () => ({ runCheck }),
    [runCheck]
  );
  return (
    <ConnectorCheckActionsProvider value={actions}>
      {children({ createReady, optionalFailedCount, hasNamedChecks })}
    </ConnectorCheckActionsProvider>
  );
}

async function submitConnector<T>(
  connector: ConnectorBase<T>,
  connectorId?: number,
  fakeCredential?: boolean
): Promise<{
  errorDetail?: string;
  isSuccess: boolean;
  response?: Connector<T>;
  /** The pair the mock-credential create made, when it reports one. */
  ccPairId?: number | null;
}> {
  const isUpdate = connectorId !== undefined;
  if (!connector.connector_specific_config) {
    connector.connector_specific_config = {} as T;
  }

  try {
    if (fakeCredential) {
      const response = await fetch(
        "/api/manage/admin/connector-with-mock-credential",
        {
          method: isUpdate ? "PATCH" : "POST",
          headers: {
            "Content-Type": "application/json",
          },
          body: JSON.stringify({ ...connector }),
        }
      );
      if (response.ok) {
        // The mock-credential create answers with the new pair's id.
        return {
          isSuccess: true,
          ccPairId: await readCreatedCCPairId(response),
        };
      } else {
        const errorData = await response.json();
        return { errorDetail: String(errorData.detail), isSuccess: false };
      }
    } else {
      const response = await fetch(
        BASE_CONNECTOR_URL + (isUpdate ? `/${connectorId}` : ""),
        {
          method: isUpdate ? "PATCH" : "POST",
          headers: {
            "Content-Type": "application/json",
          },
          body: JSON.stringify(connector),
        }
      );

      if (response.ok) {
        const responseJson = await response.json();
        return { isSuccess: true, response: responseJson };
      } else {
        const errorData = await response.json();
        return { errorDetail: String(errorData.detail), isSuccess: false };
      }
    }
  } catch (error) {
    return { errorDetail: String(error), isSuccess: false };
  }
}

export interface AddConnectorFormProps {
  connector: ConfigurableSources;
  /** Set in edit mode: the form edits this pair instead of creating one. */
  edit?: ConnectorEditTarget;
}

/**
 * The setup form for one valid, non-federated source. It is its own
 * component so its hooks never run behind the wrapper's early returns. The
 * edit page renders it in edit mode.
 */
export function AddConnectorForm({ connector, edit }: AddConnectorFormProps) {
  const t = useTranslations("admin.connectorsList");
  const capsT = useTranslations("common.playground.caps");
  const { caps, isLoading: capsLoading } = usePlaygroundCaps();
  // The server refuses a connector past the playground's cap; the form says
  // so before the attempt.
  const capReached = !edit && capReachedFor(caps.connectors);
  const editT = useTranslations("admin.connectorEdit");
  const indexingT = useTranslations("admin.indexing");
  const oneDriveT = useTranslations("admin.connectorsList.oneDrive");
  // The string-pair editor (InputKeyValue) shows these same messages.
  const keyValueT = useTranslations("opal.keyValue");
  const navigation = useNavigation();
  const settings = useSettings();
  // Whether the source had checks of its own when Create was clicked; the
  // checks gate knows, and Formik's submit takes no arguments.
  const namedChecksAtSubmit = useRef(false);

  const { isScopedManager } = usePermissionAuthority(
    Permission.MANAGE_CONNECTORS
  );
  const businessTier = useTierAtLeast(Tier.BUSINESS);

  // Get credential spec and configuration
  const credentialSpec = getCredentialSpec(connector);
  const configuration: ConnectionConfiguration =
    useConnectorConfiguration(connector);
  // Fields bound to the credential sit above the credential section. The
  // submit below still reads the full configuration.
  const credentialBoundFields = splitCredentialBoundFields(
    connector,
    configuration
  );
  // Form keys that are not connector config: tab controls, and the typed
  // account, which Create sends as the credential.
  const formControlFieldNames = connectorFormControlFieldNames(configuration, [
    NEW_ACCOUNT_FIELD,
    SAVED_ACCOUNT_FIELD,
    SAVED_ACCOUNT_KEY_FIELD,
  ]);

  // In edit mode, the file connector's files are a list of stored and
  // staged file ids, not files picked for upload.
  const editsFileList = edit !== undefined && connector === "file";
  const contentConfiguration: ConnectionConfiguration = editsFileList
    ? {
        ...credentialBoundFields.rest,
        values: credentialBoundFields.rest.values.filter(
          (field) => field.type !== "file"
        ),
      }
    : credentialBoundFields.rest;
  // Edit mode fills the form with the pair's state once, at mount.
  const [editValues] = useState(() =>
    edit
      ? editInitialValues(
          connector,
          configuration,
          edit.ccPair,
          edit.dataAccessGroupIds
        )
      : null
  );

  const [uploading, setUploading] = useState(false);
  const [creatingConnector, setCreatingConnector] = useState(false);
  // Create warns of failed non-required checks before it runs.
  const advisoryModal = useCreateModal();
  // Each Create click mounts a fresh advisory, so one closed by a lost account can open again.
  const [advisoryRequest, setAdvisoryRequest] = useState(0);
  // Counts View Failed Checks clicks, so the checks card opens and scrolls into view.
  const [expandChecksRequest, setExpandChecksRequest] = useState(0);
  // Edit mode: the plan shown for review, with the proposal it was computed
  // for, so a stale plan can be computed again.
  const [planning, setPlanning] = useState(false);
  const [editPlan, setEditPlan] = useState<{
    proposal: ConnectorEditProposal;
    plan: ConnectorEditPlanResponse;
  } | null>(null);
  const editPlanModal = useCreateModal();

  const planEdit = async (
    target: ConnectorEditTarget,
    proposal: ConnectorEditProposal
  ) => {
    setPlanning(true);
    try {
      const outcome = await planConnectorEdit(target.ccPair.id, proposal);
      if (outcome.kind === "error") {
        toast.error(editT("planFailed.toast", { detail: outcome.detail }));
        return;
      }
      setEditPlan({ proposal, plan: outcome.plan });
      editPlanModal.toggle(true);
    } finally {
      setPlanning(false);
    }
  };

  /**
   * Plans the edit the form proposes. The plan takes a saved account only, so
   * a typed one must be saved first.
   */
  const submitEdit = async (
    values: ConnectorFormValues,
    target: ConnectorEditTarget,
    targetInitialValues: ConnectorFormValues
  ): Promise<void> => {
    const account = accountFor(values);
    if (account !== null && isDraftCredential(account)) {
      toast.error(editT("typedAccount.toast"));
      return;
    }
    await planEdit(
      target,
      buildEditProposal({
        values,
        initialValues: targetInitialValues,
        configuration,
        ccPair: target.ccPair,
        credentialId: account?.id ?? target.ccPair.credential.id,
      })
    );
  };

  // Connector creation timeout management
  const timeoutErrorHappenedRef = useRef<boolean>(false);
  const connectorIdRef = useRef<number | null>(null);

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- clears the request refs on unmount so a late response sees no connector
  useEffect(() => {
    return () => {
      // Cleanup refs when component unmounts
      timeoutErrorHappenedRef.current = false;
      connectorIdRef.current = null;
    };
  }, []);

  // Hooks for Google Drive and Gmail credentials

  // Sources without a credential spec skip the credential section.
  const noCredentials = credentialSpec == null;

  // The new account is part of this form: its fields live under
  // NEW_ACCOUNT_FIELD and validate with the rest while it is chosen.
  const tValidation = useTranslations("admin.credentials.validation");
  const fieldCopy = useCredentialFieldCopy(connector);
  const typedSpec = typedAccountSpec(connector);
  // The account's fields follow the connector form (Confluence Cloud or Data
  // Center), so its schema is built for the form's values.
  const accountSchemaFor = (
    values: Readonly<Record<string, unknown>>
  ): NewAccountSchema | null => {
    const spec = typedAccountSpec(connector, values);
    return spec
      ? newAccountSchema(spec, {
          fieldTitle: (key) => fieldCopy(key, spec.fields[key]).title,
          required: (field) => tValidation("required", { field }),
          empty: (field) => tValidation("empty", { field }),
          invalidEmail: (field) => tValidation("invalidEmail", { field }),
          fileRequired: (field) => tValidation("fileRequired", { field }),
          authMethodRequired: tValidation("authMethodRequired"),
        })
      : null;
  };

  /**
   * The chosen account for these form values: the saved pick; else the typed
   * one when its values are valid.
   */
  const boundFieldNames = credentialBoundFieldNames(connector);
  /**
   * The saved pick, unless the new account was typed into since it was made
   * or the credential-bound fields (such as the realm) now rule it out.
   */
  const pickedAccountOf = (
    values: Readonly<Record<string, unknown>>
  ): Credential<any> | null => {
    const saved = savedAccountOf(values);
    if (saved === null) return null;
    if (newAccountKeyOf(values) !== values[SAVED_ACCOUNT_KEY_FIELD]) {
      return null;
    }
    return credentialMatchesBoundFields(
      boundFieldNames,
      credentialSpec?.fields ?? {},
      saved.credential_json ?? {},
      values
    )
      ? saved
      : null;
  };

  /**
   * The form values once `credential` is picked: the fields it fills, such
   * as the connector name, the new account started over when asked, and the
   * new-account values the pick holds for.
   */
  const pickValues = (
    values: ConnectorFormValues,
    credential: Credential<any>,
    resetNewAccount: NewAccountValues | undefined,
    userChoseAccess: boolean
  ): ConnectorFormValues => {
    const next: ConnectorFormValues = {
      ...values,
      ...credentialFieldValues(configuration, values, credential),
      [SAVED_ACCOUNT_FIELD]: credential,
    };
    if (resetNewAccount !== undefined) {
      next[NEW_ACCOUNT_FIELD] = resetNewAccount;
    }
    next[SAVED_ACCOUNT_KEY_FIELD] = newAccountKeyOf(next);
    next.access_type = accessTypeFor(next, userChoseAccess);
    return next;
  };
  /** The form's first values, with the access type the account allows. */
  const withInitialAccess = (
    values: ConnectorFormValues
  ): ConnectorFormValues => ({
    ...values,
    access_type: accessTypeFor(values, edit !== undefined),
  });

  /** The access type these values hold once the account's limits apply. */
  const accessTypeFor = (
    values: ConnectorFormValues,
    userChose: boolean
  ): AccessType =>
    resolveAccessType(values.access_type, {
      connector,
      businessTier,
      isScopedManager,
      // The chosen account: a typed one counts once its values are valid.
      credential: accountFor(values),
      userChose,
    });

  const accountFor = (
    values: Record<string, unknown>
  ): Credential<any> | DraftCredential | null =>
    pickedAccountOf(values) ||
    typedDraft(connector, accountSchemaFor(values), values) ||
    null;

  // The page body waits for the source's saved credentials: no connector
  // can be set up without them. Sources without credentials fetch nothing and go
  // straight to the form. The credential step calls the same hook; SWR
  // shares the requests.
  const { isLoading: credentialsLoading, error: credentialLoadError } =
    useCredentialLoad(connector, { enabled: !noCredentials });

  const selectAccountMessage = useBindingGateMessage({
    kind: "selectCredential",
  });
  // The rest of the form also waits for the capability checks. Each visit
  // starts without a run. Sources without a credential step have no checks.
  useResetConnectorChecks(connector);
  // A check run saves a typed account as a draft; Create names that draft.
  useResetSavedDraftCredential(connector);
  const { savedDraft } = useSavedDraftCredential(connector);
  const checksT = useTranslations("admin.connectorChecks");

  // The picked day at midnight UTC, as the API stores it.
  const indexingStartIso = (indexingStart: string | null) => {
    return indexingStart ? new Date(indexingStart).toISOString() : null;
  };

  const displayName = getSourceDisplayName(connector) || connector;

  // The docs sit at the end of the header sentence, so the whole page has
  // one pointer to them rather than one per form. One message holds both,
  // so translators place the link.
  const docsLink = getSourceDocLink(connector);
  const headerSentence = t("header.description", {
    source: displayName,
    // Admin-set, so escaped whenever the sentence is parsed as markdown.
    appName: docsLink ? escapeMarkdown(settings.appName) : settings.appName,
    hasDocs: docsLink ? "true" : "false",
    url: docsLink ?? "",
  });
  const headerDescription = docsLink
    ? markdown(headerSentence)
    : headerSentence;
  const sourceMetadata = getSourceMetadata(connector);
  const hasFederatedOption = sourceMetadata.federated === true;
  // A new connector opens on its own page, as a saved edit does. Without
  // the pair's id, the status page lists it.
  const onSuccess = (ccPairId: number | null) => {
    toast.success(indexingT("connectorCreated.toast"));
    void refreshPlaygroundCaps();
    navigation.go(
      ccPairId === null
        ? "/admin/indexing-status"
        : `/admin/connector/${ccPairId}`
    );
  };

  const credentialsFailed = credentialLoadError !== undefined;

  const initialValues: ReturnType<typeof createConnectorInitialValues> =
    createConnectorInitialValues(connector);
  // A new connector's schedule starts at the backend's defaults (seconds).
  // Edit mode lays the pair's own values over these.
  if (settings.default_refresh_freq !== undefined) {
    initialValues.refreshFreq = settings.default_refresh_freq / 60;
  }
  if (settings.default_pruning_freq !== undefined) {
    initialValues.pruneFreq = settings.default_pruning_freq / 3600;
  }
  if (typedSpec) {
    initialValues[NEW_ACCOUNT_FIELD] = initialNewAccountValues(typedSpec);
  }
  // The picked saved account. Clicking a saved card picks it; typing into
  // the new account drops the pick (see AuthenticationAccountSection). Edit
  // mode starts on the pair's credential.
  initialValues[SAVED_ACCOUNT_FIELD] = edit?.ccPair.credential ?? null;
  initialValues[SAVED_ACCOUNT_KEY_FIELD] = newAccountKeyOf(initialValues);

  /**
   * The form's errors that block Create. A typed account's errors do not
   * while a saved account is picked: the typed one is not used then.
   */
  const createConnectorFromForm = async (
    values: typeof initialValues
  ): Promise<void> => {
    const {
      name,
      groups,
      group_roles,
      data_access_group_ids,
      access_type: formAccessType,
      restrict_access_to_groups,
      restriction_group_ids,
      pruneFreq,
      indexingStart,
      refreshFreq,
      checkFreq,
      auto_sync_options,
      ...configValues
    } = values;

    const wireAccess = toWireAccess(formAccessType, {
      restrict_access_to_groups,
      restriction_group_ids,
    });
    const access_type = wireAccess.access_type;
    // A private connector's readers; its `groups` are its managers, each
    // with a role.
    const dataAccess =
      access_type === "private" ? data_access_group_ids : undefined;
    const manageAccess = toManageAccess(groups, group_roles);

    const connectorSpecificConfig = connectorConfigFromForm(
      connector,
      configuration,
      configValues,
      formControlFieldNames
    );

    // Apply advanced configuration-specific transforms.
    const advancedConfiguration: any = {
      // The backend stores whole seconds.
      pruneFreq: pruneFreq === undefined ? null : Math.round(pruneFreq * 3600),
      indexingStart: indexingStartIso(indexingStart),
      refreshFreq:
        refreshFreq === undefined ? null : Math.round(refreshFreq * 60),
    };

    // File-specific handling
    const selectedFiles = Array.isArray(values.file_locations)
      ? values.file_locations
      : values.file_locations
        ? [values.file_locations]
        : [];

    // Google sites-specific handling
    if (connector == "google_sites") {
      const response = await submitGoogleSite(
        selectedFiles,
        values?.base_url,
        advancedConfiguration.refreshFreq,
        advancedConfiguration.pruneFreq,
        advancedConfiguration.indexingStart,
        values.access_type,
        groups,
        name,
        dataAccess,
        manageAccess
      );
      if (response) {
        onSuccess(response.ccPairId);
      }
      return;
    }
    // File-specific handling
    if (connector == "file") {
      setUploading(true);
      try {
        const response = await submitFiles(
          selectedFiles,
          name,
          access_type,
          groups,
          dataAccess,
          manageAccess
        );
        if (response) {
          onSuccess(response.ccPairId);
        }
      } catch (error) {
        toast.error(t("add.fileUploadFailed.toast"));
      } finally {
        setUploading(false);
      }

      return;
    }

    setCreatingConnector(true);
    try {
      const timeoutPromise = new Promise<"timeout">((resolve) =>
        setTimeout(() => resolve("timeout"), CONNECTOR_CREATION_TIMEOUT_MS)
      );

      const connectorData: ConnectorBase<any> = {
        connector_specific_config: connectorSpecificConfig,
        input_type: isLoadState(connector) ? "load_state" : "poll", // single case
        name: name,
        source: connector,
        access_type: access_type,
        refresh_freq: advancedConfiguration.refreshFreq || null,
        prune_freq: advancedConfiguration.pruneFreq || null,
        indexing_start: advancedConfiguration.indexingStart || null,
        // Only a source with checks of its own runs them on a schedule.
        // Cleared, it is null: the checks run only on request.
        check_freq:
          namedChecksAtSubmit.current && typeof checkFreq === "number"
            ? Math.round(checkFreq * 3600)
            : null,
        groups: groups,
      };
      const connectorCreationPromise = (async () => {
        const credential = noCredentials ? null : accountFor(values);
        if (!credential) {
          const { errorDetail, isSuccess, response, ccPairId } =
            await submitConnector<any>(connectorData, undefined, true);

          // Store the connector id immediately for potential timeout
          if (response?.id) {
            connectorIdRef.current = response.id;
          }
          if (isSuccess) {
            onSuccess(ccPairId ?? null);
          } else {
            toast.error(t("add.error.toast", { detail: errorDetail ?? "" }));
          }
          timeoutErrorHappenedRef.current = false;
          return;
        }

        // With credential: one request creates the connector and pairs
        // it, saving a typed account on the way.
        const credentialRef = toCredentialRef(credential);
        if (credentialRef) {
          const createResponse = await createConnectorWithCredential({
            connector: connectorData,
            pairing: credentialPairMetadata(
              name,
              access_type,
              groups,
              auto_sync_options,
              undefined,
              access_type === SYNC_RESTRICTED_ACCESS_TYPE
                ? wireAccess.restriction_group_ids
                : dataAccess,
              manageAccess
            ),
            credential: toCredentialRequest(credentialRef, savedDraft),
            credentialSharing: isDraftCredential(credential)
              ? credential.sharing
              : undefined,
          });
          if (createResponse.ok) {
            onSuccess(await readCreatedCCPairId(createResponse));
          } else if (!timeoutErrorHappenedRef.current) {
            // Only show error if timeout didn't happen
            const errorData = await createResponse.json();
            if (
              errorData.error_code === "CREDENTIAL_NOT_FOUND" &&
              !isDraftCredential(credential)
            ) {
              // The saved account is gone from this user's reach. The
              // account section sees it leave the list, says so and drops
              // the pick.
              await refreshSourceCredentials(connector);
            } else {
              toast.error(errorData.detail || errorData.message);
            }
          }
        }

        timeoutErrorHappenedRef.current = false;
        return;
      })();

      const result = await Promise.race([
        connectorCreationPromise.then(() => "created" as const),
        timeoutPromise,
      ]);

      if (result === "timeout") {
        timeoutErrorHappenedRef.current = true;
        toast.error(
          t("add.timeout.toast", {
            seconds: CONNECTOR_CREATION_TIMEOUT_MS / 1000,
          })
        );

        if (connectorIdRef.current) {
          await deleteConnector(connectorIdRef.current);
          connectorIdRef.current = null;
        }
      }
      return;
    } finally {
      setCreatingConnector(false);
    }
  };

  /**
   * What the header button and Formik's submit run. Edit mode plans the edit
   * and never creates a connector.
   */
  const submitForm = async (
    formValues: typeof initialValues
  ): Promise<void> => {
    const values = withCredentialConfig(
      configuration,
      formValues,
      accountFor(formValues)
    );
    if (edit) {
      if (editValues) await submitEdit(values, edit, editValues);
      return;
    }
    await createConnectorFromForm(values);
  };

  // The schedule starts at the backend's defaults, which the settings carry;
  // Formik reads its initial values once.
  if (settings.isLoading) return <PageLoader />;

  return (
    <Formik
      // Edit mode lays the pair's state over the create form's values, so
      // form-only fields (e.g. the typed account) keep their defaults.
      initialValues={withInitialAccess(
        editValues ? { ...initialValues, ...editValues } : initialValues
      )}
      // Create is disabled while the form has errors, so they must exist
      // before the first edit; fields still show theirs only once touched.
      validateOnMount
      validationSchema={createConnectorValidationSchema(
        connector,
        // Edit mode leaves the manage groups alone, so it needs none.
        isScopedManager && edit === undefined,
        {
          required: (field) => tValidation("required", { field }),
          ...(edit === undefined &&
            // The File connector has no Schedule section to fill in.
            connector !== "file" && {
              // The titles are terse, so a blank field names its range.
              scheduleRequired: {
                refreshFreq: t("scheduled.rangeRequired", {
                  min: MIN_REFRESH_FREQ_MINUTES,
                  max: MAX_REFRESH_FREQ_MINUTES,
                }),
                pruneFreq: t("scheduled.rangeRequired", {
                  min: MIN_SCHEDULE_HOURS,
                  max: MAX_PRUNE_FREQ_HOURS,
                }),
              },
            }),
          oneDriveUsersRequired: oneDriveT(
            "indexingScope.specific.users.required"
          ),
          confluenceCqlRequired: t(
            "connectors.confluence.fields.cql_query.required"
          ),
          confluenceScopeRequired: t(
            "connectors.confluence.fields.space.required"
          ),
          restrictionGroupsRequired: t(
            "settings.documentAccess.sync.restrictionRequired"
          ),
          stringPairEmptyKey: keyValueT("emptyKey"),
          stringPairDuplicateKey: keyValueT("duplicateKey"),
        },
        configuration
      ).shape({
        // The account choice is part of the form: a saved pick, or a valid
        // typed account. A saved pick leaves the typed account unchecked.
        [NEW_ACCOUNT_FIELD]: noCredentials
          ? Yup.mixed()
          : Yup.lazy((_value, { parent }) => {
              if (pickedAccountOf(parent) !== null) return Yup.mixed();
              return (
                accountSchemaFor(parent) ??
                Yup.mixed().test(
                  "account-required",
                  selectAccountMessage ?? "",
                  () => false
                )
              );
            }),
      })}
      onSubmit={submitForm}
    >
      {(formikProps) => {
        // The submit (create, upload, edit plan) runs through Formik; staging
        // edit-mode files uploads outside it.
        const busy = formikProps.isSubmitting || uploading;
        // Edit mode keeps the loaded access type.
        const userChoseAccess: boolean =
          edit !== undefined || formikProps.touched.access_type === true;
        // Applies the chosen account's limits to the access type.
        const resolveAccess = (values: ConnectorFormValues): void => {
          const next = accessTypeFor(values, userChoseAccess);
          if (next !== formikProps.values.access_type) {
            void formikProps.setFieldValue("access_type", next);
          }
        };
        const formCredential = accountFor(formikProps.values);
        const formCredentialId: number | null =
          formCredential !== null && !isDraftCredential(formCredential)
            ? formCredential.id
            : null;
        const canCreate = noCredentials || formCredential !== null;
        const newAccountReady =
          typedDraft(
            connector,
            accountSchemaFor(formikProps.values),
            formikProps.values
          ) !== null;
        const showAdvancedBoundFields =
          !configuration.advancedValuesVisibleCondition ||
          configuration.advancedValuesVisibleCondition(
            formikProps.values,
            formCredential
          );
        const visibleBoundFields = [
          ...credentialBoundFields.values,
          ...(showAdvancedBoundFields
            ? credentialBoundFields.advancedValues
            : []),
        ].filter((field) => !field.hidden);
        const hasVisibleBoundFields = visibleBoundFields.length > 0;
        const checkedCredential = canCreate ? formCredential : null;
        // Another account than the pair's is a credential swap; the plan
        // offers to keep what is indexed or to re-index in full. A typed
        // account is another account too.
        const credentialSwapped: boolean =
          edit !== undefined &&
          formCredential !== null &&
          formCredentialId !== edit.ccPair.credential.id;
        // The configuration unlocks once the credential and the
        // credential-bound fields are a valid combination.
        return (
          <BoundFieldsGate
            source={connector}
            credential={noCredentials ? null : toCredentialRef(formCredential)}
            credentialSelected={canCreate}
            currentCredential={formCredential}
            allBoundFields={[
              ...credentialBoundFields.values,
              ...credentialBoundFields.advancedValues,
            ]}
            visibleBoundFields={visibleBoundFields}
          >
            {(gate) => {
              const configUnlocked = gate.status === "unlocked";
              const gateMessage = gate.message;
              return (
                <ConnectorChecksGate
                  source={connector}
                  credential={toCredentialRef(checkedCredential)}
                  credentialValues={checkedCredential}
                  ccPairId={edit?.ccPair.id ?? null}
                >
                  {(checks) => {
                    // Only a missing account locks the configuration. The bound
                    // fields and the checks hold back Create, not the form, so a
                    // check run never locks the field that started it.
                    const formUnlocked: boolean = canCreate;
                    // The same reason whether or not the form is locked: Disabled
                    // only shows it while locked, and a steady tooltip keeps the
                    // form mounted across a lock toggle.
                    const formLockReason: string | undefined =
                      selectAccountMessage ?? undefined;
                    // The server checks: the credential binding and the required
                    // capability checks. Non-required checks never block Create.
                    const createReady: boolean =
                      configUnlocked && (noCredentials || checks.createReady);
                    const createLockReason: string | undefined = !configUnlocked
                      ? (gateMessage ?? undefined)
                      : !createReady
                        ? checksT("lockReason")
                        : (firstFormikError(formikProps.errors) ?? undefined);
                    const hasContentFields: boolean =
                      visibleConnectorFields(
                        contentConfiguration,
                        formikProps.values,
                        formCredential
                      ).length > 0 ||
                      contentConfiguration.subtext !== undefined ||
                      editsFileList;
                    // The file source has no start date.
                    const indexesFromStart: boolean = connector !== "file";
                    // The form decides field validity, the account included (none
                    // can be picked while the accounts load or after they fail).
                    // Only the server checks and a running submit or upload add to it.
                    const createDisabled: boolean =
                      !formikProps.isValid ||
                      !createReady ||
                      busy ||
                      capReached;
                    return (
                      <SettingsLayouts.Root
                        loading={credentialsLoading || capsLoading}
                        width="sm"
                      >
                        <SettingsLayouts.Header
                          icon={sourceMetadata.icon}
                          moreIcon1={SvgArrowExchange}
                          moreIcon2={Logo}
                          title={
                            edit
                              ? editT("header.title", {
                                  name: edit.ccPair.name,
                                })
                              : displayName
                          }
                          // Failed, the page offers nothing to set up, so the header drops
                          // its docs pointer; the Connect button stays, disabled.
                          description={
                            edit
                              ? editT("header.description", {
                                  source: displayName,
                                })
                              : credentialsFailed
                                ? t("header.description", {
                                    source: displayName,
                                    appName: settings.appName,
                                    hasDocs: "false",
                                    url: "",
                                  })
                                : headerDescription
                          }
                          divider
                          actions={[
                            <Button
                              key="cancel"
                              prominence="secondary"
                              disabled={busy}
                              onClick={() =>
                                navigation.go(
                                  edit
                                    ? `/admin/connector/${edit.ccPair.id}`
                                    : "/admin/connectors"
                                )
                              }
                            >
                              {t("header.cancelButton.label")}
                            </Button>,
                            // Always present.
                            <Button
                              key="connect"
                              disabled={createDisabled}
                              tooltip={
                                capReached
                                  ? capsT("connectorsTooltip")
                                  : createDisabled
                                    ? createLockReason
                                    : undefined
                              }
                              icon={busy ? IconLoader : undefined}
                              onClick={async () => {
                                const errors = await formikProps.validateForm();
                                if (Object.keys(errors).length === 0) {
                                  // Edit mode's plan lists failed checks itself.
                                  if (!edit && checks.optionalFailedCount > 0) {
                                    setAdvisoryRequest((count) => count + 1);
                                    advisoryModal.toggle(true);
                                    return;
                                  }
                                  namedChecksAtSubmit.current =
                                    checks.hasNamedChecks;
                                  await formikProps.submitForm();
                                } else {
                                  // The failing field can sit in a folded section, so name it.
                                  const message = firstFormikError(errors);
                                  if (message !== null) toast.error(message);
                                  // Marks every field touched, so its error shows.
                                  formikProps.handleSubmit();
                                }
                              }}
                            >
                              {edit
                                ? editT("header.reviewButton.label")
                                : t("header.connectButton.label")}
                            </Button>,
                          ]}
                        >
                          <PlaygroundCapsNotice
                            // Editing adds no connector, so its count is left out.
                            caps={edit ? { ...caps, connectors: null } : caps}
                            source={connector}
                          />
                          {hasFederatedOption && !edit && (
                            <MessageCard
                              variant="info"
                              title={t("add.federated.tooltip.title")}
                              description={t(
                                "add.federated.tooltip.description"
                              )}
                              bottomChildren={
                                <Button
                                  prominence="secondary"
                                  onClick={() =>
                                    navigation.go(
                                      `/admin/connectors/${connector}?mode=federated`
                                    )
                                  }
                                >
                                  {t("add.federated.tooltip.link.label")}
                                </Button>
                              }
                            />
                          )}
                        </SettingsLayouts.Header>

                        <SettingsLayouts.Body>
                          {credentialsFailed ? (
                            // The same frame as PageLoader, so loading and failure sit
                            // in one place.
                            <PageCenter>
                              <IllustrationContent
                                illustration={SvgPlugBroken}
                                title={t("add.credentialsLoadFailed.title")}
                                description={t(
                                  "add.credentialsLoadFailed.description"
                                )}
                              />
                            </PageCenter>
                          ) : (
                            <>
                              <StickyBox.Root>
                                <Section
                                  gap={6}
                                  alignItems="stretch"
                                  width="full"
                                >
                                  {hasVisibleBoundFields && (
                                    <>
                                      <CredentialBoundFields
                                        fields={credentialBoundFields.values}
                                        advancedFields={
                                          credentialBoundFields.advancedValues
                                        }
                                        showAdvancedFields={
                                          showAdvancedBoundFields
                                        }
                                        values={formikProps.values}
                                        connector={connector}
                                        currentCredential={formCredential}
                                        fieldErrors={gate.fieldErrors}
                                        // An edit can drop the picked account,
                                        // and its limits on the access type.
                                        onFieldBlur={() => {
                                          gate.requestCheck();
                                          resolveAccess(formikProps.values);
                                        }}
                                      />
                                      {!noCredentials && (
                                        <Divider
                                          paddingParallel={0}
                                          paddingPerpendicular={0}
                                        />
                                      )}
                                    </>
                                  )}

                                  {!noCredentials && (
                                    <AuthenticationAccountSection
                                      connector={connector}
                                      accessType={
                                        formikProps.values.access_type
                                      }
                                      currentCredential={pickedAccountOf(
                                        formikProps.values
                                      )}
                                      onCredentialChange={(
                                        credential,
                                        resetNewAccount
                                      ) => {
                                        if (credential === null) {
                                          void formikProps.setFieldValue(
                                            SAVED_ACCOUNT_FIELD,
                                            null
                                          );
                                          void formikProps.setFieldValue(
                                            "access_type",
                                            accessTypeFor(
                                              {
                                                ...formikProps.values,
                                                [SAVED_ACCOUNT_FIELD]: null,
                                              },
                                              userChoseAccess
                                            )
                                          );
                                          return;
                                        }
                                        // One write, so validation sees the pick
                                        // with the values it holds for.
                                        void formikProps.setValues(
                                          pickValues(
                                            formikProps.values,
                                            credential,
                                            resetNewAccount,
                                            userChoseAccess
                                          )
                                        );
                                      }}
                                      onNewAccountMethodChange={(method) =>
                                        resolveAccess({
                                          ...formikProps.values,
                                          [NEW_ACCOUNT_FIELD]: {
                                            ...getIn(
                                              formikProps.values,
                                              NEW_ACCOUNT_FIELD
                                            ),
                                            authentication_method: method,
                                          },
                                        })
                                      }
                                      // Typing into the new account can make it
                                      // the chosen account, or drop a pick.
                                      onNewAccountBlur={() =>
                                        resolveAccess(formikProps.values)
                                      }
                                      newAccountReady={newAccountReady}
                                      checkedCredential={checkedCredential}
                                      // A typed account's binding waits for a run,
                                      // so the checks stay open for it.
                                      checksLocked={
                                        !configUnlocked &&
                                        gate.reason?.kind !== "runChecks"
                                      }
                                      editCCPairId={edit?.ccPair.id ?? null}
                                      expandChecksRequest={expandChecksRequest}
                                    />
                                  )}

                                  {credentialSwapped && (
                                    <MessageCard
                                      variant="info"
                                      title={editT("credentialSwap.title")}
                                      description={editT(
                                        "credentialSwap.description"
                                      )}
                                    />
                                  )}

                                  {(!noCredentials ||
                                    hasVisibleBoundFields) && (
                                    <Divider
                                      paddingParallel={0}
                                      paddingPerpendicular={0}
                                    />
                                  )}

                                  {/* Locked, under one Disabled that blocks pointer
                        and keyboard, until an account is selected. */}
                                  <Disabled
                                    disabled={!formUnlocked}
                                    tooltip={formLockReason}
                                    // The locked form is page-tall: the tooltip stays
                                    // level with the pointer, not the form's middle.
                                    tooltipAlign="follow"
                                    data-testid="connector-form"
                                  >
                                    <Section
                                      gap={6}
                                      alignItems="stretch"
                                      width="full"
                                    >
                                      {/* A source with no fields (Gmail) shows only the
                                start date; the file source shows neither. */}
                                      {(hasContentFields ||
                                        indexesFromStart) && (
                                        <>
                                          <ConnectorContentSection
                                            config={contentConfiguration}
                                            values={formikProps.values}
                                            connector={connector}
                                            currentCredential={formCredential}
                                            reportScope={
                                              formCredentialId === null
                                                ? null
                                                : {
                                                    credentialId:
                                                      formCredentialId,
                                                    connectorId:
                                                      edit?.ccPair.connector
                                                        .id ?? null,
                                                  }
                                            }
                                            disabled={!formUnlocked}
                                            hasFields={hasContentFields}
                                            indexingStart={indexesFromStart}
                                          >
                                            {edit && editsFileList && (
                                              <EditFileLocations
                                                ccPairId={edit.ccPair.id}
                                                // Review waits for the upload: a plan
                                                // made earlier would miss its files.
                                                onUploadingChange={setUploading}
                                              />
                                            )}
                                          </ConnectorContentSection>

                                          <Divider
                                            paddingParallel={0}
                                            paddingPerpendicular={0}
                                          />
                                        </>
                                      )}
                                      <ConnectorSettingsSection
                                        connector={connector}
                                        currentCredential={formCredential}
                                        disabled={!formUnlocked}
                                        editing={edit !== undefined}
                                      />

                                      {connector !== "file" && (
                                        <>
                                          <Divider
                                            paddingParallel={0}
                                            paddingPerpendicular={0}
                                          />
                                          <ScheduleSection
                                            showCheckFreq={
                                              checks.hasNamedChecks
                                            }
                                            disabled={!formUnlocked}
                                          />
                                        </>
                                      )}
                                    </Section>
                                  </Disabled>
                                </Section>
                              </StickyBox.Root>
                            </>
                          )}
                          <advisoryModal.Provider>
                            {!edit && (
                              <FailedChecksAdvisoryModal
                                key={advisoryRequest}
                                failedCount={checks.optionalFailedCount}
                                canCreate={!createDisabled}
                                onClose={() => advisoryModal.toggle(false)}
                                onViewChecks={() => {
                                  advisoryModal.toggle(false);
                                  setExpandChecksRequest((count) => count + 1);
                                }}
                                onProceed={async () => {
                                  advisoryModal.toggle(false);
                                  namedChecksAtSubmit.current =
                                    checks.hasNamedChecks;
                                  await formikProps.submitForm();
                                }}
                              />
                            )}
                          </advisoryModal.Provider>
                          <editPlanModal.Provider>
                            {edit && editPlan && (
                              <EditPlanModal
                                key={editPlan.plan.plan_id}
                                planResponse={editPlan.plan}
                                onApply={async (request) => {
                                  const outcome = await applyConnectorEdit(
                                    edit.ccPair.id,
                                    request
                                  );
                                  if (outcome.kind === "applied") {
                                    toast.success(editT("applied.toast"));
                                    navigation.go(
                                      `/admin/connector/${edit.ccPair.id}`
                                    );
                                  }
                                  return outcome;
                                }}
                                onReplan={() =>
                                  planEdit(edit, editPlan.proposal)
                                }
                                onClose={() => editPlanModal.toggle(false)}
                              />
                            )}
                          </editPlanModal.Provider>
                        </SettingsLayouts.Body>
                      </SettingsLayouts.Root>
                    );
                  }}
                </ConnectorChecksGate>
              );
            }}
          </BoundFieldsGate>
        );
      }}
    </Formik>
  );
}

export interface AddConnectorWrapperProps {
  connector: ConfigurableSources;
}

/** The saved account picked in the form, or null. */
function savedAccountOf(
  values: Readonly<Record<string, unknown>>
): Credential<any> | null {
  const value = values[SAVED_ACCOUNT_FIELD];
  // SAFETY: only the account picker writes this field, always a saved
  // Credential or null.
  return value && typeof value === "object" ? (value as Credential<any>) : null;
}

export default function AddConnectorWrapper({
  connector,
}: AddConnectorWrapperProps) {
  const t = useTranslations("admin.connectorsList");
  const navigation = useNavigation();
  const searchParams = useSearchParams();
  const mode = searchParams.get("mode"); // 'federated' or 'regular'

  useToastFromQuery({
    oauth_failed: {
      message: t("oauthFailed.toast"),
      type: "error",
    },
  });

  if (!isValidSource(connector) || !isSourceAvailable(connector)) {
    return (
      <SettingsLayouts.Root width="sm">
        <SettingsLayouts.Header
          icon={SvgAlertCircle}
          title={t("invalidConnector.title", { connector })}
        />
        <SettingsLayouts.Body>
          <div className="me-auto">
            <Button onClick={() => navigation.go("/admin/indexing-status")}>
              {t("invalidConnector.homeButton.label")}
            </Button>
          </div>
        </SettingsLayouts.Body>
      </SettingsLayouts.Root>
    );
  }

  const sourceMetadata = getSourceMetadata(connector);
  const supportsFederated = sourceMetadata.federated === true;

  // Only show federated form if explicitly requested via URL parameter
  const showFederatedForm = mode === "federated" && supportsFederated;

  if (showFederatedForm) {
    return (
      <div className="flex justify-center w-full h-full">
        <div className="mt-12 w-full max-w-4xl mx-auto">
          <FederatedConnectorForm connector={connector} />
        </div>
      </div>
    );
  }

  return <AddConnectorForm connector={connector} />;
}
