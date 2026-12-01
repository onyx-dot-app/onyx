import { buildArtifactUrl } from "@/app/craft/services/apiServices";
import { readPreviewChunks } from "@/lib/filePreview/readPreviewChunks";
import { FetchError } from "@/lib/fetcher";

export type BinaryPreviewKind = "docx" | "spreadsheet" | "audio" | "video";

export function binaryPreviewKind(path: string): BinaryPreviewKind | undefined {
  if (/\.docx$/i.test(path)) return "docx";
  if (/\.(xlsx|xls|ods)$/i.test(path)) return "spreadsheet";
  if (/\.(mp3|wav|m4a|ogg|flac|aac)$/i.test(path)) return "audio";
  if (/\.(mp4|webm|mov)$/i.test(path)) return "video";
  return undefined;
}

type BinaryPreviewData =
  | { blob: Blob; tooLarge?: false }
  | { tooLarge: true; blob?: never };

/** Bound downloads even when the server omits Content-Length. */
export async function fetchBinaryPreview(
  sessionId: string,
  path: string,
  maxBytes: number
): Promise<BinaryPreviewData> {
  const response = await fetch(buildArtifactUrl(sessionId, path), {
    cache: "no-store",
  });
  if (!response.ok)
    throw new FetchError(
      `Failed to fetch preview: ${response.status}`,
      response.status,
      null
    );
  const body = await readPreviewChunks(response, maxBytes);
  if (body.kind === "tooLarge") return { tooLarge: true };
  if (body.kind === "noBody") {
    const blob = await response.blob();
    return blob.size > maxBytes ? { tooLarge: true } : { blob };
  }
  return {
    blob: new Blob(body.chunks, {
      type: response.headers.get("Content-Type") || "application/octet-stream",
    }),
  };
}
