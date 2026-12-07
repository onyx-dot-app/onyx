import type { ErrorResponseBody } from "@/lib/fetcher";

const CONFIG_URL = "/api/admin/image-generation/config";

/** Throws the server's error detail, or an empty message for the caller to
 *  replace with its own translated text. */
async function throwOnError(response: Response) {
  if (response.ok) return;
  const error: ErrorResponseBody = await response.json().catch(() => ({}));
  throw new Error(error.detail ?? "");
}

export async function setDefaultImageGenerationConfig(
  imageProviderId: string
): Promise<void> {
  const response = await fetch(`${CONFIG_URL}/${imageProviderId}/default`, {
    method: "POST",
  });
  await throwOnError(response);
}

export async function unsetDefaultImageGenerationConfig(
  imageProviderId: string
): Promise<void> {
  const response = await fetch(`${CONFIG_URL}/${imageProviderId}/default`, {
    method: "DELETE",
  });
  await throwOnError(response);
}
