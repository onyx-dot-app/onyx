/**
 * All of the app's navigation: eager `go` / `linkTo` / `clampedBack`, the URL
 * reads that follow a click at once, the `PendingRoute` loader, and Next's
 * own route reads and server helpers, so code
 * outside Opal never imports `next/navigation` or `next/link`. See README.md.
 */
export {
  useNavigation,
  useUrl,
  subscribeUrl,
  guardHistoryMoves,
  listenForHistoryGuards,
  usePathname,
  useQuery,
  useSearchParams,
  useRoutePathname,
  useRouteSearchParams,
  useRenderedPathname,
  useRouteRendering,
  loadPage,
  otherOriginUrl,
  isPlainClick,
  isAppRoute,
  Navigation,
  type NavigationOptions,
  type LinkProps,
} from "@opal/navigation/hooks";
export {
  NavLink,
  PendingRoute,
  RouteUrl,
  KeptPage,
  ShownOnly,
  useKeptPageShown,
  CurrentUrl,
  type KeptPageProps,
  type CurrentUrlProps,
  type NavLinkProps,
  type PendingRouteProps,
} from "@opal/navigation/components";
export {
  useParams,
  useSelectedLayoutSegment,
  useSelectedLayoutSegments,
  redirect,
  permanentRedirect,
  notFound,
  RedirectType,
  type ReadonlyURLSearchParams,
} from "@opal/navigation/next";
