/**
 * All of the app's navigation: eager `go` / `linkTo` / `clampedBack`, the
 * `PendingRoute` loader, and Next's own URL reads and server helpers, so code
 * outside Opal never imports `next/navigation` or `next/link`. See README.md.
 */
export {
  useNavigation,
  useUrl,
  subscribeUrl,
  useUrlPathname,
  useUrlQuery,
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
  usePathname,
  useSearchParams,
  useParams,
  useSelectedLayoutSegment,
  useSelectedLayoutSegments,
  redirect,
  permanentRedirect,
  notFound,
  RedirectType,
  type ReadonlyURLSearchParams,
} from "@opal/navigation/next";
