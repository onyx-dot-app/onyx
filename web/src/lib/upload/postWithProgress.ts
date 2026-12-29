export interface UploadProgressOptions {
  /** Called with the fraction of the request body sent, from 0 to 1. */
  onProgress?: (progress: number) => void;
  signal?: AbortSignal;
}

/** A non-2xx response to an upload request. */
export class UploadRequestError extends Error {
  readonly status: number;
  readonly responseText: string;

  constructor(status: number, responseText: string) {
    super(`Upload failed (Status: ${status})`);
    this.name = "UploadRequestError";
    this.status = status;
    this.responseText = responseText;
  }
}

export function isUploadCancelled(error: unknown): boolean {
  return error instanceof Error && error.name === "AbortError";
}

function cancelledError(): Error {
  const error = new Error("Upload cancelled");
  error.name = "AbortError";
  return error;
}

/**
 * POSTs the form and resolves with the parsed JSON response. fetch cannot
 * report upload progress, so this uses XMLHttpRequest.
 */
export function postWithProgress<T>(
  url: string,
  form: FormData,
  { onProgress, signal }: UploadProgressOptions = {}
): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    if (signal?.aborted) {
      reject(cancelledError());
      return;
    }
    const xhr = new XMLHttpRequest();
    xhr.open("POST", url);
    if (onProgress) {
      xhr.upload.addEventListener("progress", (event) => {
        if (event.lengthComputable && event.total > 0) {
          onProgress(event.loaded / event.total);
        }
      });
    }
    xhr.addEventListener("load", () => {
      if (xhr.status < 200 || xhr.status >= 300) {
        reject(new UploadRequestError(xhr.status, xhr.responseText));
        return;
      }
      try {
        resolve(JSON.parse(xhr.responseText));
      } catch (error) {
        reject(error);
      }
    });
    xhr.addEventListener("error", () => reject(new Error("Upload failed")));
    xhr.addEventListener("abort", () => reject(cancelledError()));
    const abortRequest = () => xhr.abort();
    signal?.addEventListener("abort", abortRequest, { once: true });
    xhr.addEventListener("loadend", () =>
      signal?.removeEventListener("abort", abortRequest)
    );
    xhr.send(form);
  });
}
