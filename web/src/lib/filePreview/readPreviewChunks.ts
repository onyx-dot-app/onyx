type PreviewChunks =
  | { kind: "chunks"; chunks: Uint8Array<ArrayBuffer>[]; size: number }
  | { kind: "tooLarge" }
  | { kind: "noBody" };

/** Cancel an oversized download even when its length is unknown until a chunk arrives. */
export async function readPreviewChunks(
  response: Response,
  maxBytes: number
): Promise<PreviewChunks> {
  if (Number(response.headers.get("Content-Length")) > maxBytes) {
    await response.body?.cancel();
    return { kind: "tooLarge" };
  }
  const reader = response.body?.getReader();
  if (!reader) return { kind: "noBody" };

  const chunks: Uint8Array<ArrayBuffer>[] = [];
  let size = 0;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) return { kind: "chunks", chunks, size };
      size += value.byteLength;
      if (size > maxBytes) {
        await reader.cancel();
        return { kind: "tooLarge" };
      }
      chunks.push(value);
    }
  } finally {
    reader.releaseLock();
  }
}
