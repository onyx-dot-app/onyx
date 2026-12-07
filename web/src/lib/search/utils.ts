import { ValidSources } from "@/lib/connectors/types/source";
import { MinimalOnyxDocument, OnyxDocument } from "@/lib/search/types";
import { transformLinkUri } from "@/lib/utils";

export const openExternalLink = (url: string) => {
  const safeUrl = transformLinkUri(url);
  if (safeUrl) {
    window.open(safeUrl, "_blank", "noopener,noreferrer");
  }
};

export function getDocumentSourceTypes(
  document: Pick<OnyxDocument, "source_type" | "source_types">
): ValidSources[] {
  return document.source_types?.length
    ? [...new Set(document.source_types)]
    : [document.source_type];
}

export function documentMatchesAnySource(
  document: Pick<OnyxDocument, "source_type" | "source_types">,
  selectedSources: ValidSources[]
): boolean {
  return (
    selectedSources.length === 0 ||
    getDocumentSourceTypes(document).some((source) =>
      selectedSources.includes(source)
    )
  );
}

export function countDocumentsBySource(
  documents: Pick<OnyxDocument, "source_type" | "source_types">[]
): Map<ValidSources, number> {
  const counts = new Map<ValidSources, number>();
  for (const document of documents) {
    for (const source of getDocumentSourceTypes(document)) {
      counts.set(source, (counts.get(source) ?? 0) + 1);
    }
  }
  return counts;
}

/** The chat file behind a document. A citation saved before the backend kept
 * `file_id` falls back to its ID without the file connector's prefix. */
export function documentFileId(document: MinimalOnyxDocument): string {
  return (
    document.file_id ?? document.document_id.replace(/^FILE_CONNECTOR__/, "")
  );
}

// If we have a link, open it in a new tab (including if it's a file)
// If above fails and we have a file, update the presenting document
/** An uploaded file, or a document whose file Onyx stored (such as a CSV
 * on a Windows file share), has a preview. Another document without a link
 * has nothing to open. */
export function hasDocumentPreview(document: {
  source_type: ValidSources;
  file_id?: string | null;
}): boolean {
  return (
    document.source_type === ValidSources.File ||
    document.source_type === ValidSources.UserFile ||
    !!document.file_id
  );
}

export const openDocument = (
  document: OnyxDocument,
  updatePresentingDocument?: (document: MinimalOnyxDocument) => void
) => {
  if (document.link) {
    openExternalLink(document.link);
  } else if (hasDocumentPreview(document)) {
    updatePresentingDocument?.(document);
  }
};
