import type { StreamCursor } from "@/app/app/services/streamingModels";
import type { PacketType } from "@/app/app/services/lib";

/** The server sends a heartbeat every 15 s on a stream with no output, so
 * three missed ones mean that the connection is dead. */
export const STREAM_SILENCE_LIMIT_MS = 45_000;

const silenceError = () => new Error("The connection stopped responding.");

/**
 * Opens a stream. A request with no response headers for
 * `STREAM_SILENCE_LIMIT_MS` is aborted and fails, so a caller that tries again
 * leaves no dead request open. `signal` also closes the open stream.
 */
export async function fetchStream(
  url: string,
  signal?: AbortSignal
): Promise<Response> {
  signal?.throwIfAborted();
  const attempt = new AbortController();
  signal?.addEventListener("abort", () => attempt.abort(signal.reason), {
    once: true,
    // An attempt that timed out leaves no listener on the caller's signal.
    signal: attempt.signal,
  });
  const timer = setTimeout(
    () => attempt.abort(silenceError()),
    STREAM_SILENCE_LIMIT_MS
  );
  try {
    return await fetch(url, { signal: attempt.signal });
  } finally {
    clearTimeout(timer);
  }
}

/** Rejects when `read` gives nothing for `STREAM_SILENCE_LIMIT_MS`. */
async function failWhenSilent<T>(read: Promise<T>): Promise<T> {
  let timer: ReturnType<typeof setTimeout> | undefined;
  try {
    return await Promise.race([
      read,
      new Promise<never>((_, reject) => {
        timer = setTimeout(
          () => reject(silenceError()),
          STREAM_SILENCE_LIMIT_MS
        );
      }),
    ]);
  } finally {
    clearTimeout(timer);
  }
}

export async function* handleSSEStream<T extends PacketType | StreamCursor>(
  streamingResponse: Response,
  signal?: AbortSignal
): AsyncGenerator<T, void, unknown> {
  const reader = streamingResponse.body?.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  // The server prepares a turn without heartbeats, before its first line.
  let started = false;
  if (signal) {
    signal.addEventListener("abort", () => {
      reader?.cancel();
    });
  }
  try {
    while (true) {
      const read = reader?.read();
      const rawChunk = await (started && read ? failWhenSilent(read) : read);
      started = true;
      if (!rawChunk) {
        throw new Error("Unable to process chunk");
      }
      const { done, value } = rawChunk;
      if (done) {
        break;
      }

      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split("\n");
      buffer = lines.pop() || "";

      for (const line of lines) {
        if (line.trim() === "") continue;

        try {
          const data: T = JSON.parse(line);
          yield data;
        } catch (error) {
          console.error("Error parsing SSE data:", error);

          const jsonObjects = line.match(/\{[^{}]*\}/g);
          if (jsonObjects) {
            for (const jsonObj of jsonObjects) {
              try {
                const data: T = JSON.parse(jsonObj);
                yield data;
              } catch (innerError) {
                console.error("Error parsing extracted JSON:", innerError);
              }
            }
          }
        }
      }
    }

    if (buffer.trim() !== "") {
      try {
        const data: T = JSON.parse(buffer);
        yield data;
      } catch (error) {
        console.error("Error parsing remaining buffer:", error);
      }
    }
  } finally {
    // Abandoning the generator (early return/break in a consumer's for-await)
    // must release the connection, not just stop reading it.
    void reader?.cancel().catch(() => {});
  }
}
