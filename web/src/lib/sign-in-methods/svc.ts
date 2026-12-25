import { FetchError, parseErrorDetail } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";

/**
 * Removes one of the current user's sign-in methods. The server also signs
 * out every session of the user, this one included.
 */
export async function removeMySignInMethod(methodId: number): Promise<void> {
  const response = await fetch(`${SWR_KEYS.userSignInMethods}/${methodId}`, {
    method: "DELETE",
  });
  if (!response.ok) {
    const detail = await parseErrorDetail(response, "Request failed");
    throw new FetchError(detail, response.status, { detail });
  }
}
