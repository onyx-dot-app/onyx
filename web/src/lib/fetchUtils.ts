export const getErrorMsg = async (response: Response) => {
  if (response.ok) {
    return null;
  }
  const responseJson = await response.json();
  return responseJson.message || responseJson.detail || "Unknown error";
};

type ResponseChunks =
  | { kind: "chunks"; chunks: Uint8Array<ArrayBuffer>[]; size: number }
  | { kind: "tooLarge" }
  | { kind: "noBody" };

/** Cancel an oversized download even when its length is unknown until a chunk arrives. */
export async function readBoundedResponseChunks(
  response: Response,
  maxBytes: number
): Promise<ResponseChunks> {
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

/** Joins the chunks that `readBoundedResponseChunks` read into one array. */
export function joinChunks(
  chunks: Uint8Array<ArrayBuffer>[],
  size: number
): Uint8Array<ArrayBuffer> {
  const bytes = new Uint8Array(size);
  let offset = 0;
  for (const chunk of chunks) {
    bytes.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return bytes;
}

/** Reads a whole response up to `maxBytes`; null when it is larger. */
export async function readBoundedBytes(
  response: Response,
  maxBytes: number
): Promise<Uint8Array<ArrayBuffer> | null> {
  const body = await readBoundedResponseChunks(response, maxBytes);
  if (body.kind === "tooLarge") return null;
  if (body.kind === "noBody") {
    // A response without a stream reads whole
    const whole = new Uint8Array(await response.arrayBuffer());
    return whole.byteLength > maxBytes ? null : whole;
  }
  return joinChunks(body.chunks, body.size);
}
