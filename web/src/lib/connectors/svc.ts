import type { FileUploadResponse } from "@onyx-ai/shared/api";
import type { ManageAccessEntry } from "@/lib/connectors/accessType";
import { mutate } from "swr";
import { toast } from "@opal/layouts";
import { createConnector, runConnector } from "@/lib/connector";
import { createCredential, linkCredential } from "@/lib/credentials/svc";
import {
  FetchError,
  parseErrorDetail,
  type ErrorResponseBody,
} from "@/lib/fetcher";
import { groupConnectorFiles } from "@/lib/uploadGroups";

import { buildCCPairInfoUrl } from "@/lib/connectors/utils";
import type { FileConfig, GoogleSitesConfig } from "@/lib/connectors/types";
import { AccessType } from "@/lib/types";
import { ValidSources } from "@/lib/connectors/types/source";
import type {
  CredentialBindingCheckRequest,
  CredentialBindingCheckResponse,
} from "@/lib/connectors/bindingGate";

/** POSTs `url`. Resolves to `null` once the server takes it, else to its error detail or `fallback`. */
async function postForError(
  url: string,
  fallback: string
): Promise<string | null> {
  try {
    const response = await fetch(url, { method: "POST" });
    return response.ok ? null : await parseErrorDetail(response, fallback);
  } catch {
    return fallback;
  }
}

/** Cancels one running or queued index attempt. Resolves to `null` or the error message. */
export function cancelIndexAttempt(
  indexAttemptId: number,
  fallback: string
): Promise<string | null> {
  return postForError(
    `/api/manage/admin/index-attempt/${indexAttemptId}/cancel`,
    fallback
  );
}

/** Starts a pair's first index attempt despite its failed checks. Resolves to `null` or the error message. */
export function releaseIndexingHold(
  ccPairId: number,
  fallback: string
): Promise<string | null> {
  return postForError(
    `/api/manage/admin/cc-pair/${ccPairId}/release-indexing-hold`,
    fallback
  );
}

export async function triggerIndexing(
  fromBeginning: boolean,
  connectorId: number,
  credentialId: number,
  ccPairId: number
): Promise<{ success: boolean; message: string }> {
  const errorMsg = await runConnector(
    connectorId,
    [credentialId],
    fromBeginning
  );

  mutate(buildCCPairInfoUrl(ccPairId));

  if (errorMsg) {
    return {
      success: false,
      message: errorMsg,
    };
  } else {
    return {
      success: true,
      message: "Triggered connector run",
    };
  }
}

/** Starts a permission sync on a perm-synced pair. Resolves to `null` or the error message. */
export function triggerPermissionSync(
  ccPairId: number,
  fallback: string
): Promise<string | null> {
  return postForError(
    `/api/manage/admin/cc-pair/${ccPairId}/sync-permissions`,
    fallback
  );
}

/** Asks for a prune of the pair, which removes indexed docs that the source no longer has. Resolves to `null` or the error message. */
export function triggerPrune(
  ccPairId: number,
  fallback: string
): Promise<string | null> {
  return postForError(`/api/manage/admin/cc-pair/${ccPairId}/prune`, fallback);
}

/** A created connector's pair, `null` on a failed create. */
export type CreatedConnector = { ccPairId: number | null } | null;

/** A refused request, thrown for the caller to show. */
function requestError(
  action: string,
  response: Response,
  body: ErrorResponseBody
): FetchError {
  return new FetchError(`${action} - ${body.detail}`, response.status, body);
}

/**
 * The id of the cc-pair a pairing or create call made: the backend answers
 * with a `StatusResponse` whose `data` is that id. `null` when it is missing.
 */
export async function readCreatedCCPairId(
  response: Response
): Promise<number | null> {
  const body: unknown = await response.json();
  if (typeof body !== "object" || body === null || !("data" in body)) {
    return null;
  }
  return typeof body.data === "number" ? body.data : null;
}

/** Uploads the files and creates a File connector for them. A refused upload,
 * create or link throws a `FetchError` for the caller to show; a later
 * failure is shown here and returns `null`. */
export const submitFiles = async (
  selectedFiles: File[],
  name: string,
  access_type: AccessType,
  groups?: number[],
  /** Who reads a private connector's documents; left out, its `groups` do. */
  dataAccess?: number[],
  /** The manage groups with their roles; given, it replaces `groups`. */
  manageAccess?: ManageAccessEntry[]
): Promise<CreatedConnector> => {
  let filePaths: string[] = [];
  let fileNames: string[] = [];
  let zipMetadataFileId: string | null = null;
  for (const group of groupConnectorFiles(selectedFiles)) {
    const formData = new FormData();
    group.forEach((file) => {
      formData.append("files", file);
    });

    const response = await fetch("/api/manage/admin/connector/file/upload", {
      method: "POST",
      body: formData,
    });
    const responseJson: Partial<FileUploadResponse> & ErrorResponseBody =
      await response.json();
    if (!response.ok) {
      throw requestError("Unable to upload files", response, responseJson);
    }
    // A zip can hold more files than `push(...)` takes as arguments.
    filePaths = filePaths.concat(responseJson.file_paths ?? []);
    fileNames = fileNames.concat(responseJson.file_names ?? []);
    zipMetadataFileId ??= responseJson.zip_metadata_file_id ?? null;
  }

  const connector = await createConnector<FileConfig>({
    name: "FileConnector-" + Date.now(),
    source: ValidSources.File,
    input_type: "load_state",
    connector_specific_config: {
      file_locations: filePaths,
      file_names: fileNames,
      zip_metadata_file_id: zipMetadataFileId,
    },
    refresh_freq: null,
    prune_freq: null,
    indexing_start: null,
    access_type: access_type,
    groups: groups,
  });

  // Since there is no "real" credential associated with a file connector
  // we create a dummy one here so that we can associate the CC Pair with a
  // user. This is needed since the user for a CC Pair is found via the credential
  // associated with it.
  const createCredentialResponse = await createCredential({
    credential_json: {},
    admin_public: true,
    source: ValidSources.File,
    curator_public: true,
    groups: groups,
    name,
  });
  if (!createCredentialResponse.ok) {
    const errorMsg = await createCredentialResponse.text();
    toast.error(`Error creating credential for CC Pair - ${errorMsg}`);
    return null;
  }
  const credentialId = (await createCredentialResponse.json()).id;

  const credentialResponse = await linkCredential(
    connector.id,
    credentialId,
    name,
    access_type,
    groups,
    undefined,
    undefined,
    dataAccess,
    manageAccess
  );
  if (!credentialResponse.ok) {
    throw requestError(
      "Unable to link connector to credential",
      credentialResponse,
      await credentialResponse.json()
    );
  }
  const ccPairId = await readCreatedCCPairId(credentialResponse);

  const runConnectorErrorMsg = await runConnector(connector.id, [0]);
  if (runConnectorErrorMsg) {
    toast.error(`Unable to run connector - ${runConnectorErrorMsg}`);
    return null;
  }

  toast.success("Successfully uploaded files!");
  return { ccPairId };
};

/** Uploads the site's zip and creates a Google Sites connector. A refused
 * upload, create or link throws a `FetchError` for the caller to show; a later
 * failure is shown here and returns `null`. */
export const submitGoogleSite = async (
  selectedFiles: File[],
  base_url: string,
  refreshFreq: number,
  pruneFreq: number,
  indexingStart: string | null,
  access_type: AccessType,
  groups: number[],
  name?: string,
  /** Who reads a private connector's documents; left out, its `groups` do. */
  dataAccess?: number[],
  /** The manage groups with their roles; given, it replaces `groups`. */
  manageAccess?: ManageAccessEntry[]
): Promise<CreatedConnector> => {
  const uploadCreateAndTriggerConnector = async () => {
    const formData = new FormData();

    selectedFiles.forEach((file) => {
      formData.append("files", file);
    });

    const response = await fetch(
      "/api/manage/admin/connector/file/upload?unzip=false",
      {
        method: "POST",
        body: formData,
      }
    );
    const responseJson: Partial<FileUploadResponse> & ErrorResponseBody =
      await response.json();
    if (!response.ok) {
      throw requestError("Unable to upload files", response, responseJson);
    }

    const filePaths = responseJson.file_paths;
    if (!filePaths || filePaths.length === 0) {
      toast.error(
        "File upload was successful, but no file path was returned. Cannot create connector."
      );
      return null;
    }

    const filePath = filePaths[0];
    if (filePath === undefined) {
      toast.error(
        "File upload was successful, but file path is undefined. Cannot create connector."
      );
      return null;
    }

    const connector = await createConnector<GoogleSitesConfig>({
      name: name ? name : `GoogleSitesConnector-${base_url}`,
      source: ValidSources.GoogleSites,
      input_type: "load_state",
      connector_specific_config: {
        base_url: base_url,
        zip_path: filePath,
      },
      access_type: access_type,
      refresh_freq: refreshFreq,
      prune_freq: pruneFreq,
      indexing_start: indexingStart,
    });

    const credentialResponse = await linkCredential(
      connector.id,
      0,
      base_url,
      access_type,
      groups,
      undefined,
      undefined,
      dataAccess,
      manageAccess
    );
    if (!credentialResponse.ok) {
      throw requestError(
        "Unable to link connector to credential",
        credentialResponse,
        await credentialResponse.json()
      );
    }
    const ccPairId = await readCreatedCCPairId(credentialResponse);

    const runConnectorErrorMsg = await runConnector(connector.id, [0]);
    if (runConnectorErrorMsg) {
      toast.error(`Unable to run connector - ${runConnectorErrorMsg}`);
      return null;
    }
    toast.success("Successfully created Google Site connector!");
    return { ccPairId };
  };

  try {
    const response = await uploadCreateAndTriggerConnector();
    return response;
  } catch (e) {
    if (e instanceof FetchError) throw e;
    return null;
  }
};

const OAUTH_REDIRECT_ERROR = "Unable to start OAuth";
const OAUTH_REDIRECT_LOG_ERROR = "Failed to fetch OAuth redirect URL";

interface OAuthRedirectResponse {
  redirect_url: string;
}

export async function getConnectorOauthRedirectUrl(
  connector: ValidSources,
  additional_kwargs: Record<string, string>
): Promise<string> {
  try {
    const queryParams = new URLSearchParams({
      desired_return_url: `${window.location.pathname}${window.location.search}${window.location.hash}`,
      ...additional_kwargs,
    });
    const response = await fetch(
      `/api/connector/oauth/authorize/${connector}?${queryParams.toString()}`
    );

    if (!response.ok) {
      throw new Error(await parseErrorDetail(response, OAUTH_REDIRECT_ERROR));
    }

    const data: OAuthRedirectResponse = await response.json();
    return data.redirect_url;
  } catch (error) {
    console.error(`${OAUTH_REDIRECT_LOG_ERROR} for ${connector}:`, error);
    throw error;
  }
}

const BINDING_CHECK_ERROR = "Unable to check the credential";

/**
 * Checks the credential-bound fields of an unsaved form against a saved
 * credential or the user's draft. Sends no credential values.
 */
export async function checkCredentialBinding(
  credentialId: number,
  request: CredentialBindingCheckRequest
): Promise<CredentialBindingCheckResponse> {
  const response = await fetch(
    `/api/manage/admin/credential/${credentialId}/binding-check`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(request),
    }
  );
  if (!response.ok) {
    throw new Error(await parseErrorDetail(response, BINDING_CHECK_ERROR));
  }
  const body: CredentialBindingCheckResponse = await response.json();
  return body;
}
