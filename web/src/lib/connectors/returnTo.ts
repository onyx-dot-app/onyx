import Cookies from "js-cookie";
import { isAppRoute, useSearchParams } from "@opal/navigation";
import type { Route } from "next";
import { validateInternalRedirect } from "@/lib/auth/utils";
import {
  CONNECTOR_RETURN_PARAM,
  connectorReturnCookieName,
} from "@/lib/constants";

/** `path` with the page to go back to, or `path` alone when there is none.
 * Keeps a query `path` already has. */
export function withConnectorReturn(
  path: string,
  returnTo: string | null
): Route | null {
  const [pathname, query] = path.split("?", 2);
  const params = new URLSearchParams(query);
  if (returnTo) params.set(CONNECTOR_RETURN_PARAM, returnTo);
  const search = params.toString();
  const url = search ? `${pathname}?${search}` : (pathname ?? "");
  return isAppRoute(url) ? url : null;
}

/** The validated page this connector page goes back to, if one was given. */
export function useConnectorReturn(): Route | null {
  const returnTo = validateInternalRedirect(
    useSearchParams().get(CONNECTOR_RETURN_PARAM)
  );
  return returnTo && isAppRoute(returnTo) ? returnTo : null;
}

/** Keeps the page to go back to across a Google sign-in, for the callback
 * route to pass on; clears one left by an earlier sign-in when there is
 * none. */
export function keepConnectorReturnForSignIn(
  connector: "gmail" | "google-drive",
  returnTo: Route | null
): void {
  const name = connectorReturnCookieName(connector);
  if (returnTo) {
    // Ten minutes, as the sign-in's own credential cookie.
    Cookies.set(name, returnTo, {
      expires: 1 / 144,
      path: "/",
      sameSite: "lax",
    });
  } else {
    Cookies.remove(name, { path: "/" });
  }
}
