"use client";

import {
  createContext,
  useContext,
  useEffect,
  useMemo,
  useState,
  useSyncExternalStore,
  useTransition,
} from "react";
import type { Route } from "next";
import {
  type ReadonlyURLSearchParams,
  usePathname as useNextPathname,
  useRouter,
  useSearchParams as useNextSearchParams,
  useSelectedLayoutSegments,
} from "next/navigation";

// All of the app's navigation. There is one URL: the one that the last click
// wrote. `go` and `linkTo` write it first and ask Next for the page after.
// `usePathname`, `useSearchParams` and `useUrl` read it, so everything that
// shows where the user is (the rail, the sidebar, a title) follows the click
// in the same frame, with no choice to make. `PendingRoute` shows the URL's
// loader until Next renders the page, and the page being left keeps its own
// URL until then (`SubtreeUrlContext`). The route that Next has rendered is
// for the few places that decide what is mounted (`useRoutePathname`).
// `clampedBack` goes back without leaving the app.

type Router = ReturnType<typeof useRouter>;

export interface NavigationOptions {
  /** Leaves no history entry, so going back skips this address. */
  replace?: boolean;
  /**
   * The page renders the query on the client, so a change of the query alone
   * needs no router round trip: writing the URL is the whole switch.
   */
  shallow?: boolean;
  /** `false` keeps the scroll position, as for a tab or a query edit. */
  scroll?: boolean;
}

/** Props for a link: spread them on an anchor, a `Button` or a sidebar tab. */
export interface LinkProps<T extends string = string> {
  href: Route<T>;
  onClick: (event: React.MouseEvent<HTMLElement>) => void;
}

/** A URL as pathname and query, the same however it was read. */
function urlKey(pathname: string, search: URLSearchParams): string {
  const query = search.toString();
  return query ? `${pathname}?${query}` : pathname;
}

// A router navigation writes its URL at once and asks the router for the page
// after, which renders a moment later (more on a slow network). Set from that
// click until the route renders (`useRouteRendering`): a click meanwhile must
// go through the router too, or the earlier page would land after it.
let routeNavigationInFlight = false;

// Next applies a URL change in a transition, which React renders when it has
// time, and gives a new route's URL only with that route's first render. `go`
// tells these listeners at once, so `useUrl` follows the click in the same
// frame.
const urlListeners = new Set<() => void>();

// The URL that a click or Back wrote and that Next does not show yet. Next
// stays the source of the URL: this covers only the time from the click until
// Next's URL moves away from `from`, to the new URL or to one that Next chose
// itself (a redirect).
let ahead: { url: string; from: string } | null = null;
// Next's URL at the last commit, which is where the next click starts from.
let lastNextUrl: string | null = null;

function readUrl(): string {
  return `${window.location.pathname}${window.location.search}`;
}

function markAhead() {
  const url = readUrl();
  ahead = { url, from: ahead?.from ?? lastNextUrl ?? url };
}

let listensToHistory = false;

/**
 * Calls `listener` at once after each URL change, before anything renders
 * for it. For state outside React that must change in the same render as the
 * URL. Returns the function that stops the calls.
 */
export function subscribeUrl(listener: () => void): () => void {
  // Before any subscriber's own listener, so each reads the new URL.
  if (!listensToHistory) {
    listensToHistory = true;
    window.addEventListener("popstate", markAhead);
  }
  urlListeners.add(listener);
  window.addEventListener("popstate", listener);
  return () => {
    urlListeners.delete(listener);
    window.removeEventListener("popstate", listener);
  };
}

// Set when a guarded Back or Forward may go through. A module value and not a
// guard's own: the page renders again before the move's popstate arrives, and
// a new guard replaces the one that allowed the move.
let historyMoveAllowed = false;
// Set while the guard undoes a move: the question waits for the undo's own
// popstate, so nothing renders while the URL still names the other page.
let historyMoveUndone: (() => void) | null = null;
// The guard whose undo `historyMoveUndone` waits for. A guard that stops
// drops its own: another guard's page has no question to ask.
let historyMoveUndoneBy: ((event: PopStateEvent) => void) | null = null;
// The guards of the page, newest last: an inner one, such as a dialog's form
// over a page's form, holds the moves while it lasts, and the outer one again
// after it stops.
const historyGuards: ((event: PopStateEvent) => void)[] = [];

function onHistoryMove(event: PopStateEvent) {
  const historyGuard = historyGuards[historyGuards.length - 1];
  if (historyGuard) historyGuard(event);
  else {
    historyMoveAllowed = false;
    historyMoveUndone = null;
  }
}

/**
 * Lets `guardHistoryMoves` see Back and Forward before the router does. Window
 * listeners run in the order they were added, and the router adds its
 * popstate listener when the app hydrates, so the app calls this before
 * that, from its client instrumentation. Returns the function that removes
 * the listener.
 */
export function listenForHistoryGuards(): () => void {
  window.addEventListener("popstate", onHistoryMove);
  return () => window.removeEventListener("popstate", onHistoryMove);
}

/**
 * Holds Back and Forward on this page while `ask` decides, such as while a
 * form has unsaved changes. The browser changes the URL before any handler
 * runs, so the guard stops the router's and the `subscribeUrl` listeners and
 * goes back to the page's entry. History stays as it was: the guard moves by
 * the entries' depths (none counts as 0), and only when both have the same
 * depth does it add the page's entry again. `ask` gets the function that makes the move. The
 * newest guard holds the moves; one that stops gives them back to the guard
 * before it. A move to a #fragment of the page goes through. Returns the
 * function that stops the guard.
 */
export function guardHistoryMoves(ask: (move: () => void) => void): () => void {
  const pageUrl = window.location.href;
  const pageState: unknown = window.history.state;
  const pageDepth = entryDepth();
  function guard(event: PopStateEvent) {
    if (historyMoveAllowed) {
      historyMoveAllowed = false;
      return;
    }
    if (historyMoveUndone) {
      event.stopImmediatePropagation();
      const askNow = historyMoveUndone;
      historyMoveUndone = null;
      askNow();
      return;
    }
    // A move within the page's document, such as to a #fragment, does not
    // leave the page.
    if (withoutHash(window.location.href) === withoutHash(pageUrl)) return;
    event.stopImmediatePropagation();
    // Next can write the page's entry without the depth until the next
    // commit; the last `go` still knows it.
    const fromDepth =
      pageDepth ??
      (depthStamp?.href === pageUrl ? depthStamp.depth : null) ??
      0;
    // An entry without a depth is the first one of the tab, or one from
    // before the app: depth 0, as for `clampedBack`.
    const steps = (entryDepth() ?? 0) - fromDepth;
    if (steps !== 0) {
      historyMoveUndoneBy = guard;
      historyMoveUndone = () =>
        ask(() => {
          historyMoveAllowed = true;
          window.history.go(steps);
        });
      window.history.go(-steps);
      return;
    }
    window.history.pushState(pageState, "", pageUrl);
    ask(() => {
      historyMoveAllowed = true;
      window.history.back();
    });
  }
  historyGuards.push(guard);
  return () => {
    const index = historyGuards.indexOf(guard);
    if (index !== -1) historyGuards.splice(index, 1);
    if (historyMoveUndoneBy === guard) {
      historyMoveUndone = null;
      historyMoveUndoneBy = null;
    }
  };
}

function withoutHash(href: string): string {
  const hash = href.indexOf("#");
  return hash === -1 ? href : href.slice(0, hash);
}

/** The URL that a subtree has in place of the app's. */
export interface SubtreeUrl {
  pathname: string;
  /** The query without the `?`. */
  query: string;
}

/**
 * The URL of a subtree that must not follow the app's: a page that is hidden
 * or being left (`KeptPage`, `PendingRoute`), or a list item that reads the
 * URL only while it is the current one (`CurrentUrl`). Null gives the app's.
 */
export const SubtreeUrlContext = createContext<SubtreeUrl | null>(null);

function subscribeNothing(): () => void {
  return () => {};
}

/**
 * A value from the URL: from `heldUrl` when the caller's subtree has its own,
 * and otherwise from the app's, which is the URL that the click wrote while
 * Next still shows the one it left, and Next's after that. The snapshot is
 * the selected value, so a click renders the caller again only when the
 * value changes, and a subtree with its own URL does not listen to clicks.
 */
function useUrlFrom<T extends string | number | boolean>(
  select: (url: string) => T,
  heldUrl: string | null
): T {
  const pathname = useNextPathname();
  const query = useNextSearchParams().toString();
  const nextUrl = query ? `${pathname}?${query}` : pathname;
  useEffect(() => {
    lastNextUrl = nextUrl;
    if (ahead !== null && ahead.from !== nextUrl) ahead = null;
  });
  const snapshot = () =>
    select(
      heldUrl ??
        // The browser's URL must still be the one that was written: a URL
        // that something else wrote since is Next's to show.
        (ahead !== null && ahead.from === nextUrl && ahead.url === readUrl()
          ? ahead.url
          : nextUrl)
    );
  return useSyncExternalStore(
    heldUrl === null ? subscribeUrl : subscribeNothing,
    snapshot,
    snapshot
  );
}

/** The app's URL, at once after `go`, whatever subtree the caller is in. */
function useAppUrl<T extends string | number | boolean>(
  select: (url: string) => T
): T {
  return useUrlFrom(select, null);
}

/**
 * A value read from the URL (its pathname and query). A click renders the
 * component again only when the value changes, so `select` returns a string,
 * a number or a boolean. Use it in place of `usePathname` or
 * `useSearchParams` for a component that needs one fact from the URL, such as
 * which window it names.
 */
export function useUrl<T extends string | number | boolean>(
  select: (url: string) => T
): T {
  const held = useContext(SubtreeUrlContext);
  return useUrlFrom(
    select,
    held === null
      ? null
      : held.query
        ? `${held.pathname}?${held.query}`
        : held.pathname
  );
}

function urlPathname(url: string): string {
  return url.split("?")[0] ?? url;
}

function urlQuery(url: string): string {
  const start = url.indexOf("?");
  return start === -1 ? "" : url.slice(start + 1);
}

/** The URL's pathname, in the frame of the click that wrote it. */
export function usePathname(): string {
  return useUrl(urlPathname);
}

/** The URL's query without the `?`, in the frame of the click. */
export function useQuery(): string {
  return useUrl(urlQuery);
}

/** The URL's query, in the frame of the click that wrote it. The same query
 * gives the same object. */
export function useSearchParams(): ReadonlyURLSearchParams {
  const query = useQuery();
  // Not Next's class: the desktop app and the tests replace `next/navigation`
  // with a module that has the type alone.
  // SAFETY: Next's class is `URLSearchParams` whose writers throw, and the
  // type has no writer that a caller can use.
  return useMemo(
    () => new URLSearchParams(query) as ReadonlyURLSearchParams,
    [query]
  );
}

/**
 * The pathname of the route that Next has rendered, which follows a click
 * later than `usePathname`. Only for code that decides what is mounted for
 * the rendered route, or that records the page on screen. What shows where
 * the user is reads `usePathname`.
 */
export function useRoutePathname(): string {
  return useNextPathname();
}

/** The query of the route that Next has rendered; see `useRoutePathname`. */
export function useRouteSearchParams(): ReadonlyURLSearchParams {
  return useNextSearchParams();
}

// The same for a router request that changes only the query, which renders
// no new route: it runs in a transition (`useNavigation`), and counts here
// until that transition ends.
let queryRequestsInFlight = 0;

/** Runs a router request in the calling `useNavigation`'s transition. */
type QueryRequestRunner = (request: () => void) => void;

// Each history entry `go` creates records its depth into the app in
// `history.state`: 1 for the first page reached from a load, 2 for the next.
// An entry `go` did not create (a page load, a typed URL, a link from another
// site) has none and counts as 0, so `clampedBack` never leaves the app.
const DEPTH_KEY = "opalNavigationDepth";

/** The depth of the current history entry, or null when it has none. In a
 * popstate handler, that is the entry that the user went to. */
function entryDepth(): number | null {
  const state: unknown = window.history.state;
  if (typeof state !== "object" || state === null || !(DEPTH_KEY in state)) {
    return null;
  }
  const depth = state[DEPTH_KEY];
  return typeof depth === "number" ? depth : null;
}

function currentDepth(): number {
  return entryDepth() ?? 0;
}

// Next writes its own history state when it commits a navigation, which drops
// the depth. The last `go` keeps it here, and `useRouteRendering` writes it
// back after the commit. Back or Forward clears it, so it never lands on
// another entry with the same URL.
let depthStamp: { href: string; depth: number } | null = null;

function restoreDepth() {
  if (
    depthStamp === null ||
    window.location.href !== depthStamp.href ||
    currentDepth() === depthStamp.depth
  ) {
    return;
  }
  const state: unknown = window.history.state;
  const current = typeof state === "object" ? state : null;
  window.history.replaceState(
    Object.assign({}, current, { [DEPTH_KEY]: depthStamp.depth }),
    ""
  );
}

/** Calls the router, with options only when set, as callers always did. */
function callRouter<T extends string>(
  router: Router,
  method: "push" | "replace",
  href: Route<T>,
  scroll: boolean | undefined
) {
  if (scroll === undefined) router[method](href);
  else router[method](href, { scroll });
}

function navigate<T extends string>(
  router: Router,
  runQueryRequest: QueryRequestRunner,
  href: Route<T>,
  { replace = false, shallow = false, scroll }: NavigationOptions = {}
) {
  if (typeof window === "undefined") {
    callRouter(router, replace ? "replace" : "push", href, scroll);
    return;
  }
  // Against the current URL, so a query-only href (`?a=1`) keeps the path.
  const target = new URL(href, window.location.href);
  // A `javascript:` or `data:` URL would run, not navigate.
  if (target.protocol !== "http:" && target.protocol !== "https:") {
    throw new Error(`Refusing to navigate to a ${target.protocol} URL`);
  }
  // Another origin is not a page of this app, and history cannot hold it.
  if (target.origin !== window.location.origin) {
    loadOtherOrigin(target.href, replace);
    return;
  }
  const herePathname = window.location.pathname;
  const hereSearch = window.location.search;
  const here = urlKey(
    herePathname,
    new URLSearchParams(window.location.search)
  );
  // Already there: a second entry for the same URL would make Back look like
  // it does nothing. A new `#fragment` still counts as a move.
  if (
    urlKey(target.pathname, target.searchParams) === here &&
    target.hash === window.location.hash
  ) {
    return;
  }

  // The URL changes now, so everything that reads it follows the click at
  // once: Next keeps usePathname and useSearchParams in sync with the history
  // API. The entry records how deep into the app it is, for `clampedBack`.
  const depth = replace ? currentDepth() : currentDepth() + 1;
  const state = { [DEPTH_KEY]: depth };
  if (replace) window.history.replaceState(state, "", href);
  else window.history.pushState(state, "", href);
  markAhead();
  // A listener that throws must not stop the navigation after the URL changed.
  for (const listener of urlListeners) {
    try {
      listener();
    } catch (error) {
      console.error(error);
    }
  }
  depthStamp = { href: window.location.href, depth };
  const queryOnly = target.pathname === herePathname;
  // Any router request can land after a later shallow switch, so a shallow
  // switch goes through the router too while one is in flight.
  const requestInFlight = routeNavigationInFlight || queryRequestsInFlight > 0;
  if (shallow && queryOnly && !requestInFlight) return;
  if (!queryOnly) {
    routeNavigationInFlight = true;
    callRouter(router, "replace", href, scroll);
    return;
  }
  // A move of the hash alone requests nothing that could land late.
  if (target.search === hereSearch) {
    callRouter(router, "replace", href, scroll);
    return;
  }
  runQueryRequest(() => callRouter(router, "replace", href, scroll));
}

// A stand-in origin, so the check needs no window and runs on the server too.
const APP_ORIGIN = "http://app.invalid";

/**
 * Whether `url` is a page of this app, written in canonical form: the URL
 * parser reads it as a path on this origin and writes it back unchanged. The
 * parser that navigation uses decides every case (a tab or backslash that
 * hides a host, another scheme, an encoding), so there is no list of
 * characters to keep, and a URL that passes is exactly the URL that runs.
 * Use it to type a URL read at runtime (from storage, a query or the server)
 * before `go` or `linkTo` instead of casting it.
 */
export function isAppRoute(url: string): url is Route {
  try {
    const parsed = new URL(url, APP_ORIGIN);
    return (
      parsed.origin === APP_ORIGIN &&
      `${parsed.pathname}${parsed.search}${parsed.hash}` === url
    );
  } catch {
    return false;
  }
}

function isOtherOrigin(href: string): boolean {
  return new URL(href, window.location.href).origin !== window.location.origin;
}

/** A `#fragment` on this page, which the browser scrolls to itself. */
function isSamePageHash(href: string): boolean {
  const target = new URL(href, window.location.href);
  return (
    target.hash !== "" &&
    target.pathname === window.location.pathname &&
    target.search === window.location.search
  );
}

/**
 * A full page load: another origin, a backend route (`/api/…`), or a page
 * whose client state must start over (e.g. after sign-out). No loader shows,
 * because the document itself is replaced. For code outside a component;
 * a component calls `useNavigation().load()`.
 */
export function loadPage(
  url: string,
  { replace = false }: Pick<NavigationOptions, "replace"> = {}
) {
  if (isOtherOrigin(url)) loadOtherOrigin(url, replace);
  else if (replace) window.location.replace(url);
  else window.location.assign(url);
}

/**
 * Where a page of another origin loads from. The desktop app's main window
 * opens such pages in the browser only through its handoff: a navigation to
 * `/__desktop/open` with the token that the app gives this page, which the
 * app cancels before it loads. A page's embedded frames do not have the
 * token. Elsewhere it is the page itself.
 */
export function otherOriginUrl(href: string): string {
  const token = (
    window as Window & { __ONYX_DESKTOP__?: { handoffToken?: unknown } }
  ).__ONYX_DESKTOP__?.handoffToken;
  if (typeof token !== "string" || !token) return href;
  const handoff = new URL("/__desktop/open", window.location.origin);
  handoff.search = new URLSearchParams({ t: token, url: href }).toString();
  return handoff.href;
}

function loadOtherOrigin(href: string, replace: boolean) {
  const url = otherOriginUrl(href);
  if (replace && url === href) window.location.replace(url);
  else window.location.assign(url);
}

/**
 * Whether a click is a plain left click on a link that opens in this tab and
 * does not download, which a link may take over.
 */
export function isPlainClick(event: React.MouseEvent<HTMLElement>): boolean {
  const link = event.currentTarget;
  const target = link.getAttribute("target");
  return (
    !event.defaultPrevented &&
    (target === null || target === "_self") &&
    !link.hasAttribute("download") &&
    event.button === 0 &&
    !event.metaKey &&
    !event.ctrlKey &&
    !event.shiftKey &&
    !event.altKey
  );
}

export class Navigation {
  constructor(
    private router: Router,
    private runQueryRequest: QueryRequestRunner
  ) {}

  // Generic like Next's `router.push`, so a dynamic path such as
  // `/app/automations/${id}` type-checks against its route.

  /** Goes to a page of the app. */
  go<T extends string>(href: Route<T>, options?: NavigationOptions) {
    navigate(this.router, this.runQueryRequest, href, options);
  }

  /**
   * A link to a page of the app: its `href` (so a new tab or a copied link
   * still works) and a click handler that sends a plain click through `go`.
   * A caller with its own click handling calls `onClick` first.
   */
  linkTo<T extends string>(
    href: Route<T>,
    options?: NavigationOptions
  ): LinkProps<T> {
    return {
      href,
      onClick: (event) => {
        // A modified or middle click keeps the link's own behavior, e.g.
        // opening a new tab, and so does a link to another origin or to a
        // fragment of this page (the browser scrolls to it).
        if (
          !isPlainClick(event) ||
          isOtherOrigin(href) ||
          isSamePageHash(href)
        ) {
          return;
        }
        event.preventDefault();
        navigate(this.router, this.runQueryRequest, href, options);
      },
    };
  }

  /** Renders the current page's server components again, with fresh data. */
  refresh() {
    this.router.refresh();
  }

  /** Fetches a page's shell (down to its `loading.tsx`) ahead of a click. */
  prefetch<T extends string>(href: Route<T>) {
    this.router.prefetch(href);
  }

  /** A full page load; see `loadPage`. */
  load(url: string, options?: Pick<NavigationOptions, "replace">) {
    loadPage(url, options);
  }

  /** Loads the current document again, which resets all client state. */
  reload() {
    window.location.reload();
  }

  /**
   * Goes back when the previous history entry is a page of the app, and
   * otherwise to `fallback` in place of this entry, so it never leaves the
   * app (to another site, or to an empty tab).
   */
  clampedBack<T extends string>(fallback: Route<T>) {
    if (typeof window !== "undefined" && currentDepth() > 0) {
      window.history.back();
      return;
    }
    navigate(this.router, this.runQueryRequest, fallback, {
      replace: true,
    });
  }
}

function createQueryRequestCounter() {
  let pending = 0;
  return {
    start() {
      pending += 1;
      queryRequestsInFlight += 1;
    },
    settle() {
      queryRequestsInFlight -= pending;
      pending = 0;
    },
  };
}

export function useNavigation(): Navigation {
  const router = useRouter();
  const [isPending, startTransition] = useTransition();
  const [queryRequests] = useState(createQueryRequestCounter);
  const navigation = useMemo(
    () =>
      new Navigation(router, (request) => {
        queryRequests.start();
        startTransition(request);
      }),
    [router, queryRequests]
  );
  useEffect(() => {
    if (isPending) return;
    queryRequests.settle();
  }, [isPending, queryRequests]);
  useEffect(() => () => queryRequests.settle(), [queryRequests]);
  return navigation;
}

/**
 * A pathname in one canonical encoding: each segment decoded (a malformed one
 * stays as it is), then encoded again. `%31` and `1` match, and an encoded
 * `/` stays inside its segment, so `a%2Fb` is not `a/b`.
 */
function pathSegments(pathname: string): string {
  return pathname
    .split("/")
    .map((segment) => {
      try {
        return decodeURIComponent(segment);
      } catch {
        return segment;
      }
    })
    .map(encodeURIComponent)
    .join("/");
}

/**
 * The pathname of the page Next has rendered under `base`. It follows the
 * router, not the URL: while `go()` has written the URL of a page that has
 * not rendered yet, this still names the page on screen. Route groups name
 * no URL segment. Call it in a component that the layout at `base` renders
 * (e.g. the chrome), so the rendered segments are read below it.
 */
export function useRenderedPathname(base: string): string {
  const segments = useSelectedLayoutSegments().filter(
    (segment) => !segment.startsWith("(")
  );
  return segments.length > 0 ? `${base}/${segments.join("/")}` : base;
}

/**
 * Whether the URL is ahead of the route Next renders: `go()` wrote the URL of
 * a page that has not rendered yet. Call it in a component that the layout at
 * `base` renders (e.g. the chrome), so the rendered segments are read below it.
 */
export function useRouteRendering(base: string): boolean {
  // The app's URL, and not a subtree's: this compares it with Next's route.
  const pathname = useAppUrl(urlPathname);
  const renderedPathname = useRenderedPathname(base);
  // Segments may come decoded while the URL keeps `%31`, so compare both
  // decoded, segment by segment.
  const rendering = pathSegments(renderedPathname) !== pathSegments(pathname);
  // After each commit, not only when `rendering` changes: Next can commit a
  // new pathname together with its route, so `rendering` never turns true for
  // that navigation. Compare with the URL that `go` wrote, which a commit made
  // before Next applies the navigation does not match yet.
  useEffect(() => {
    if (
      pathSegments(renderedPathname) === pathSegments(window.location.pathname)
    ) {
      routeNavigationInFlight = false;
    }
  });
  // After each commit, since Next's own history write drops the depth.
  useEffect(() => {
    if (!rendering) restoreDepth();
  });
  useEffect(() => {
    const forget = () => {
      depthStamp = null;
    };
    window.addEventListener("popstate", forget);
    return () => window.removeEventListener("popstate", forget);
  }, []);
  return rendering;
}
