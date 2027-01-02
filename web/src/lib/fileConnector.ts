import { FetchError, type ErrorResponseBody } from "@/lib/fetcher";
import { groupConnectorFiles } from "@/lib/uploadGroups";

export interface ConnectorFileInfo {
  file_id: string;
  file_name: string;
  file_size: number | null;
  upload_date?: string;
}

export interface ConnectorFilesResponse {
  files: ConnectorFileInfo[];
  /** Every file of the connector, not just the ones in `files`. */
  total_items: number;
}

/** Files per page wherever a connector's file list is listed. */
export const CONNECTOR_FILES_PAGE_SIZE = 20;

/** Removes and adds files. More files than one request takes go in more
 * requests, one after the other, and the first has the removals. The server
 * applies each request by itself; `onSaved` gets the files it added. */
export async function updateConnectorFiles(
  connectorId: number,
  fileIdsToRemove: string[],
  filesToAdd: File[],
  onSaved?: (added: File[]) => void
): Promise<void> {
  let remainingRemovals = fileIdsToRemove;
  for (const group of groupConnectorFiles(filesToAdd)) {
    const formData = new FormData();

    formData.append("file_ids_to_remove", JSON.stringify(remainingRemovals));

    group.forEach((file) => {
      formData.append("files", file);
    });

    const response = await fetch(
      `/api/manage/admin/connector/${connectorId}/files/update`,
      {
        method: "POST",
        body: formData,
      }
    );

    if (!response.ok) {
      const error: ErrorResponseBody = await response.json();
      throw new FetchError(
        `Failed to update connector files (${response.status}): ${
          error.detail || "Unknown error"
        }`,
        response.status,
        error
      );
    }
    remainingRemovals = [];
    onSaved?.(group);
  }
}
