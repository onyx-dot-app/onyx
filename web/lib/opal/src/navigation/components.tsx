"use client";

import {
  createContext,
  useContext,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import Link from "next/link";
import type { Route } from "next";
import {
  type NavigationOptions,
  useNavigation,
  type SubtreeUrl,
  SubtreeUrlContext,
  NextUrlContext,
  RouterContext,
  useNextNavigation,
  usePathname,
  useQuery,
  useRecordNextUrl,
  useRoutePathname,
  useRouteRendering,
  useRouteSearchParams,
} from "@opal/navigation/hooks";

function RecordNextUrl({ url }: { url: string }) {
  useRecordNextUrl(url);
  return null;
}

/**
 * Reads Next's URL and router for all of `@opal/navigation`. Mount it one
 * time, around the whole app.
 */
export function NavigationProvider({ children }: { children: ReactNode }) {
  const { url, router } = useNextNavigation();
  return (
    <RouterContext.Provider value={router}>
      <NextUrlContext.Provider value={url}>
        {/* First, so that its effect runs before any effect that navigates. */}
        <RecordNextUrl url={url} />
        {children}
      </NextUrlContext.Provider>
    </RouterContext.Provider>
  );
}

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
 * finds it as it was (an unsaved draft included). Until its route is the
 * URL's again, it keeps the URL that it had, so it does not render for a URL
 * that is not its own.
 */
export function PendingRoute({ base, loader, children }: PendingRouteProps) {
  const rendering = useRouteRendering(base);
  const outer = useContext(SubtreeUrlContext);
  const held = useHeldUrl(!rendering, false);
  return (
    <>
      {rendering && loader}
      <div className={rendering ? "hidden" : "contents"}>
        <SubtreeUrlContext.Provider value={rendering ? held : outer}>
          {children}
        </SubtreeUrlContext.Provider>
      </div>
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

/**
 * The URL for a subtree: the caller's while `live` and once more when `live`
 * ends, so the subtree can see that it is no longer current. Otherwise the
 * last one it had.
 */
function useHeldUrl(live: boolean, onceMore: boolean): SubtreeUrl {
  const pathname = usePathname();
  const query = useQuery();
  const [held, setHeld] = useState({ pathname, query, live });
  if (live || (onceMore && held.live)) {
    if (held.pathname !== pathname || held.query !== query) {
      setHeld({ pathname, query, live });
    } else if (held.live !== live) {
      setHeld({ ...held, live });
    }
  }
  return held;
}

/**
 * Gives its children the URL of the route that Next has rendered, in place of
 * the one that the last click wrote. For a page with nothing around it that
 * follows a click (no rail, no sidebar, no loader): it stays as it is until
 * the next page replaces it.
 */
export function RouteUrl({ children }: { children: ReactNode }) {
  const pathname = useRoutePathname();
  const query = useRouteSearchParams().toString();
  const url = useMemo(() => ({ pathname, query }), [pathname, query]);
  return (
    <SubtreeUrlContext.Provider value={url}>
      {children}
    </SubtreeUrlContext.Provider>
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
 * showing it again at that URL is a style change, not a new render.
 */
export function KeptPage({ shown, children }: KeptPageProps) {
  const held = useHeldUrl(shown, false);
  return (
    <div className={shown ? "contents" : "hidden"}>
      <SubtreeUrlContext.Provider value={held}>
        <KeptPageShownContext.Provider value={shown}>
          {children}
        </KeptPageShownContext.Provider>
      </SubtreeUrlContext.Provider>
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
  const held = useHeldUrl(current, true);
  return (
    <SubtreeUrlContext.Provider value={held}>
      {children}
    </SubtreeUrlContext.Provider>
  );
}
