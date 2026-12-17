"use client";

import {
  createContext,
  useContext,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import {
  NavigationPromisesContext,
  PathnameContext,
  SearchParamsContext,
} from "next/dist/shared/lib/hooks-client-context.shared-runtime";
import Link from "next/link";
import type { Route } from "next";
import {
  type NavigationOptions,
  useNavigation,
  useRouteRendering,
  useUrlPathname,
  useUrlQuery,
} from "@opal/navigation/hooks";

export interface PendingRouteProps {
  /** The path of the layout that renders this, e.g. `/admin`. */
  base: string;
  /** The loader for the URL's page, shown until that page renders. */
  loader: ReactNode;
  children: ReactNode;
}

/**
 * A layout's pages behind the URL: while the URL's route renders, its loader
 * shows. The page being left stays mounted underneath, so going back to it
 * finds it as it was (an unsaved draft included).
 */
export function PendingRoute({ base, loader, children }: PendingRouteProps) {
  const rendering = useRouteRendering(base);
  return (
    <>
      {rendering && loader}
      <div className={rendering ? "hidden" : "contents"}>{children}</div>
    </>
  );
}

export interface NavLinkProps<T extends string = string>
  // `go` makes the navigation, so Link's own navigation props never apply,
  // and `href` is the only address.
  extends
    Omit<
      React.ComponentProps<typeof Link>,
      "href" | "as" | "legacyBehavior" | "replace" | "scroll" | "onNavigate"
    >,
    NavigationOptions {
  href: Route<T>;
}

/** A Next link whose plain click goes through `Navigation.go`. */
export function NavLink<T extends string>({
  href,
  replace,
  shallow,
  scroll,
  onClick,
  ...props
}: NavLinkProps<T>) {
  const link = useNavigation().linkTo(href, { replace, shallow, scroll });
  return (
    <Link
      {...props}
      href={link.href}
      onClick={(event) => {
        onClick?.(event);
        link.onClick(event);
      }}
    />
  );
}

interface KeptUrl {
  pathname: string | null;
  searchParams: URLSearchParams | null;
  live: boolean;
}

/**
 * The URL for a subtree: the app's URL while `live` and once more when `live`
 * ends, so the subtree can see that it is no longer current. Otherwise the
 * last one it had. An equal URL keeps the same objects, so the subtree does
 * not render again.
 */
function useKeptUrl(live: boolean): KeptUrl {
  const pathname = useContext(PathnameContext);
  const searchParams = useContext(SearchParamsContext);
  const [kept, setKept] = useState<KeptUrl>({ pathname, searchParams, live });
  if (live || kept.live) {
    const same =
      kept.pathname === pathname &&
      String(kept.searchParams) === String(searchParams);
    if (!same) setKept({ pathname, searchParams, live });
    else if (kept.live !== live) setKept({ ...kept, live });
  }
  return kept;
}

function KeptUrlProvider({
  pathname,
  searchParams,
  children,
}: {
  pathname: string | null;
  searchParams: URLSearchParams | null;
  children: ReactNode;
}) {
  return (
    // In development, Next's URL hooks read the app's URL from this context
    // first, and not the two below. Without it they read those, as in
    // production.
    <NavigationPromisesContext.Provider value={null}>
      <PathnameContext.Provider value={pathname}>
        <SearchParamsContext.Provider value={searchParams}>
          {children}
        </SearchParamsContext.Provider>
      </PathnameContext.Provider>
    </NavigationPromisesContext.Provider>
  );
}

export interface KeptPageProps {
  /** Whether the URL names this page now. */
  shown: boolean;
  children: ReactNode;
}

const KeptPageShownContext = createContext(true);

/**
 * Whether the `KeptPage` that holds the caller shows now; true outside one.
 * For what a page renders outside its own box, which hiding the page does not
 * hide: a portal, a modal, or a panel in a slot of the layout.
 */
export function useKeptPageShown(): boolean {
  return useContext(KeptPageShownContext);
}

/** Renders its children only while their `KeptPage` shows. */
export function ShownOnly({ children }: { children: ReactNode }) {
  return useKeptPageShown() ? children : null;
}

/**
 * A page that stays mounted while another page shows. Hidden, it keeps the
 * URL it last showed at, so it does not render for the other page's URL, and
 * showing it again at that URL is a style change, not a new render. Shown, it
 * has the URL at once after `go` (`useUrl`), so a click that changes only the
 * query renders in the same frame.
 */
export function KeptPage({ shown, children }: KeptPageProps) {
  const pathname = useUrlPathname();
  const query = useUrlQuery();
  const [kept, setKept] = useState({ pathname, query });
  if (shown && (kept.pathname !== pathname || kept.query !== query)) {
    setKept({ pathname, query });
  }
  const searchParams = useMemo(
    () => new URLSearchParams(kept.query),
    [kept.query]
  );
  return (
    <div className={shown ? "contents" : "hidden"}>
      <KeptUrlProvider pathname={kept.pathname} searchParams={searchParams}>
        <KeptPageShownContext.Provider value={shown}>
          {children}
        </KeptPageShownContext.Provider>
      </KeptUrlProvider>
    </div>
  );
}

export interface CurrentUrlProps {
  /** Whether the URL names this item now. */
  current: boolean;
  children: ReactNode;
}

/**
 * For an item of a long list of links, such as a chat in the sidebar: it
 * reads the URL only to know that it is the current one. The item gets a new
 * URL while it is current and once when it stops, so a navigation renders the
 * two items it changes, not the whole list.
 */
export function CurrentUrl({ current, children }: CurrentUrlProps) {
  const url = useKeptUrl(current);
  return (
    <KeptUrlProvider pathname={url.pathname} searchParams={url.searchParams}>
      {children}
    </KeptUrlProvider>
  );
}
