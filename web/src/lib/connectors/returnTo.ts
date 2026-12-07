import { isAppRoute, useSearchParams } from "@opal/navigation";
import type { Route } from "next";
import { validateInternalRedirect } from "@/lib/auth/utils";

/** The query parameter that names the page an add-connector page goes back
 * to once the connector is added. */
export const CONNECTOR_RETURN_PARAM = "return_to";

/** `path` with the page to go back to, or `path` alone when there is none. */
export function withConnectorReturn(
  path: string,
  returnTo: string | null
): Route | null {
  const url = returnTo
    ? `${path}?${new URLSearchParams({ [CONNECTOR_RETURN_PARAM]: returnTo })}`
    : path;
  return isAppRoute(url) ? url : null;
}

/** The validated page this connector page goes back to, if one was given. */
export function useConnectorReturn(): Route | null {
  const returnTo = validateInternalRedirect(
    useSearchParams().get(CONNECTOR_RETURN_PARAM)
  );
  return returnTo && isAppRoute(returnTo) ? returnTo : null;
}
