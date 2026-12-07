"use client";

import "@opal/layouts/sidebar/styles.css";
import useHotkey from "@opal/hooks/useHotkey";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { usePathname } from "@opal/navigation/next";
import type { LinkProps } from "@opal/navigation";
import {
  Text,
  Button,
  Divider,
  ShadowDiv,
  Spacer,
  Badge,
  Tooltip,
  type BadgeProps,
} from "@opal/components";
import { iconWrapper } from "@opal/components/buttons/icon-wrapper";
import { Disabled, Hoverable, Interactive } from "@opal/core";
import { SvgSidebar } from "@opal/icons";
import type { IconFunctionComponent, RichStr } from "@opal/types";
import { useSidebarState } from "@opal/layouts/root/components";
import {
  SidebarFoldedContext,
  SidebarLabelTooltipOffContext,
} from "@opal/layouts/sidebar/context";
import useScreenSize from "@opal/hooks/useScreenSize";
import { useOpalStrings } from "@opal/strings";

const SCROLL_POSITION_PREFIX = "opal-sidebar-scroll-";
const SIDEBAR_LOGO_HEIGHT_PX = 28;
/** Hover time on a rail tab before its sidebar peeks, so a pointer passing
 * over the rail opens nothing. */
const PEEK_OPEN_DELAY_MS = 120;
/** Time off the rail and the peek before the peek closes, so a pointer can
 * cross the gap between them. */
const PEEK_CLOSE_DELAY_MS = 250;
/** Hover time on another rail tab before an open peek switches to it, so a
 * pointer crossing tabs on its way into the peek keeps it. */
const PEEK_SWITCH_DELAY_MS = 80;
/** How long a peek takes to settle into the open sidebar; a little over the
 * dock transition in styles.css (320ms), so the column has finished widening. */
const PEEK_DOCK_MS = 340;
/** How long a closing peek fades out before its content goes; the CSS
 * opacity transition on a closing card (styles.css) takes the same time. */
const PEEK_FADE_MS = 150;

/** Pointer handlers a rail tab spreads to peek its sidebar. */
interface RailPeekHandlers {
  onPointerEnter?: (event: React.PointerEvent<HTMLElement>) => void;
  onPointerLeave?: () => void;
  onClickCapture?: (event: React.MouseEvent<HTMLElement>) => void;
}

interface RailPeek {
  /** Hovering a rail tab peeks: folded, on desktop, with `onPeekChange`. */
  enabled: boolean;
  peeking: boolean;
  /** The peek is settling into the sidebar that just unfolded. */
  docking: boolean;
  /** The peek is fading out; it keeps its content until it is gone.
   * "dismissed" (Escape) cannot be cancelled by a hover. */
  closing: false | "fade" | "dismissed";
  handlersFor: (key: string) => RailPeekHandlers;
  /** Another tab's peek is held open, so this tab's peek cannot open. */
  isBlocked: (key: string) => boolean;
  onColumnLeave: (() => void) | undefined;
}

const RailPeekContext = createContext<RailPeek>({
  enabled: false,
  peeking: false,
  docking: false,
  closing: false,
  handlersFor: () => ({}),
  isBlocked: () => false,
  onColumnLeave: undefined,
});

interface UseRailPeekOptions {
  enabled: boolean;
  folded: boolean;
  peek: string | null;
  onPeekChange: ((peek: string | null) => void) | undefined;
  /** The panel, which the peek shows as a card. */
  panelRef: React.RefObject<HTMLDivElement | null>;
}

/** Owns the peek's timing: when hovering a rail tab opens, switches, keeps,
 * docks and closes it. `peek` itself stays with the caller. */
function useRailPeek({
  enabled,
  folded,
  peek,
  onPeekChange,
  panelRef,
}: UseRailPeekOptions): RailPeek {
  const peeking = enabled && peek !== null;
  const openTimer = useRef<number | undefined>(undefined);
  const closeTimer = useRef<number | undefined>(undefined);

  // Whether the peek must stay although the pointer left: a menu or a dialog
  // opened from it renders outside it (a confirmation, the chat search), and
  // a text field in it may hold what the user is typing. A disclosure's
  // aria-expanded does not count.
  const holdsOpen = useCallback((): boolean => {
    const panel = panelRef.current;
    const focused = document.activeElement;
    return Boolean(
      panel?.querySelector(
        '[aria-haspopup]:not([aria-haspopup="false"])[aria-expanded="true"]'
      ) ||
      document.querySelector('[role="dialog"], [role="alertdialog"]') ||
      (focused &&
        panel?.contains(focused) &&
        focused.matches("input, textarea, [contenteditable='true']"))
    );
  }, [panelRef]);

  const fadeTimer = useRef<number | undefined>(undefined);
  const dismissedRef = useRef(false);
  const [closing, setClosing] = useState<false | "fade" | "dismissed">(false);
  const cancelFade = useCallback((force = false) => {
    if (fadeTimer.current === undefined) return;
    if (dismissedRef.current && !force) return;
    window.clearTimeout(fadeTimer.current);
    fadeTimer.current = undefined;
    dismissedRef.current = false;
    setClosing(false);
  }, []);

  const keepPeek = useCallback(() => {
    window.clearTimeout(closeTimer.current);
    closeTimer.current = undefined;
    cancelFade();
  }, [cancelFade]);

  const closePeekLaterRef = useRef<() => void>(() => {});
  const fadeOut = useCallback(
    (dismissed = false) => {
      window.clearTimeout(openTimer.current);
      if (dismissed) dismissedRef.current = true;
      if (fadeTimer.current !== undefined) return;
      setClosing(dismissed ? "dismissed" : "fade");
      fadeTimer.current = window.setTimeout(() => {
        fadeTimer.current = undefined;
        setClosing(false);
        if (!dismissedRef.current && holdsOpen()) {
          closePeekLaterRef.current();
          return;
        }
        dismissedRef.current = false;
        onPeekChange?.(null);
      }, PEEK_FADE_MS);
    },
    [onPeekChange, holdsOpen]
  );

  const closePeekLater = useCallback(() => {
    window.clearTimeout(closeTimer.current);
    const tryClose = () => {
      if (holdsOpen()) {
        closeTimer.current = window.setTimeout(tryClose, PEEK_CLOSE_DELAY_MS);
        return;
      }
      closeTimer.current = undefined;
      fadeOut();
    };
    closeTimer.current = window.setTimeout(tryClose, PEEK_CLOSE_DELAY_MS);
  }, [fadeOut, holdsOpen]);
  useLayoutEffect(() => {
    closePeekLaterRef.current = closePeekLater;
  }, [closePeekLater]);

  // While peeking, the document's pointer moves decide when the peek closes:
  // it stays over a peeking tab or the card, and the rest of the rail and the
  // page close it. React counts a portaled menu or dialog as inside the
  // column, so the column's own events cannot decide this.
  useEffect(() => {
    if (!peeking) return;
    const onPointerMove = (event: PointerEvent) => {
      if (event.pointerType === "touch") return;
      const target = event.target;
      const bounds = panelRef.current?.getBoundingClientRect();
      const overCard =
        bounds !== undefined &&
        event.clientX >= bounds.left &&
        event.clientX <= bounds.right &&
        event.clientY >= bounds.top &&
        event.clientY <= bounds.bottom;
      if (
        overCard ||
        (target instanceof Element &&
          (target.closest("[data-rail-peek]") ||
            panelRef.current?.contains(target)))
      ) {
        keepPeek();
      } else if (
        closeTimer.current === undefined &&
        fadeTimer.current === undefined
      ) {
        closePeekLater();
      }
    };
    document.addEventListener("pointermove", onPointerMove);
    return () => document.removeEventListener("pointermove", onPointerMove);
  }, [peeking, keepPeek, closePeekLater, panelRef]);

  const handlersFor = useCallback(
    (key: string): RailPeekHandlers =>
      enabled
        ? {
            onPointerEnter: (event) => {
              if (event.pointerType === "touch") return;
              keepPeek();
              window.clearTimeout(openTimer.current);
              if (peek !== null && peek !== key && holdsOpen()) return;
              openTimer.current = window.setTimeout(
                () => {
                  if (peek !== null && peek !== key && holdsOpen()) return;
                  // A hover after Escape reopens; the earlier fade must not
                  // end this peek.
                  cancelFade(true);
                  onPeekChange?.(key);
                },
                peek !== null ? PEEK_SWITCH_DELAY_MS : PEEK_OPEN_DELAY_MS
              );
            },
            onPointerLeave: () => {
              window.clearTimeout(openTimer.current);
              if (peek !== null) closePeekLater();
            },
            // A click that unfolds docks the peek, so it must show the
            // clicked tab's sidebar, even before the hover switch.
            onClickCapture: (event) => {
              if (
                event.button !== 0 ||
                event.metaKey ||
                event.ctrlKey ||
                event.shiftKey ||
                event.altKey
              )
                return;
              window.clearTimeout(openTimer.current);
              if (peek !== null && peek !== key) {
                cancelFade(true);
                onPeekChange?.(key);
              }
            },
          }
        : {},
    [
      enabled,
      peek,
      onPeekChange,
      keepPeek,
      closePeekLater,
      holdsOpen,
      cancelFade,
    ]
  );

  const [docking, setDocking] = useState(0);
  const dockingRef = useRef(false);
  const wasPeekingRef = useRef(false);
  useLayoutEffect(() => {
    if (wasPeekingRef.current && !folded) {
      window.clearTimeout(closeTimer.current);
      closeTimer.current = undefined;
      cancelFade(true);
      dockingRef.current = true;
      setDocking((count) => count + 1);
    } else if (folded && dockingRef.current) {
      dockingRef.current = false;
      setDocking(0);
    }
    wasPeekingRef.current = peeking;
  }, [peeking, folded, cancelFade]);
  useEffect(() => {
    if (!docking) return;
    const timer = window.setTimeout(() => {
      dockingRef.current = false;
      setDocking(0);
    }, PEEK_DOCK_MS);
    return () => window.clearTimeout(timer);
  }, [docking]);

  useEffect(() => {
    if (enabled) return;
    window.clearTimeout(openTimer.current);
    window.clearTimeout(closeTimer.current);
    closeTimer.current = undefined;
    if (peek !== null && !dockingRef.current) {
      cancelFade(true);
      onPeekChange?.(null);
    }
  }, [enabled, peek, docking, onPeekChange, cancelFade]);

  useEffect(
    () => () => {
      window.clearTimeout(openTimer.current);
      window.clearTimeout(closeTimer.current);
      window.clearTimeout(fadeTimer.current);
    },
    []
  );

  useHotkey(
    "escape",
    () => {
      const focused = document.activeElement;
      if (peek !== null && focused && panelRef.current?.contains(focused)) {
        document
          .querySelector<HTMLElement>(
            `[data-rail-peek="${CSS.escape(peek)}"] :is(a, button)`
          )
          ?.focus();
      }
      fadeOut(true);
    },
    { enabled: peeking, whileTyping: true }
  );

  const isBlocked = useCallback(
    (key: string) => enabled && peek !== null && peek !== key && holdsOpen(),
    [enabled, peek, holdsOpen]
  );

  return {
    enabled,
    peeking,
    docking: docking > 0,
    closing,
    handlersFor,
    isBlocked,
    onColumnLeave: enabled ? closePeekLater : undefined,
  };
}

const SidebarFoldableContext = createContext(false);
const SidebarRailedContext = createContext(false);

interface SidebarRootProps {
  /**
   * Whether the sidebar supports folding on desktop.
   * When `false` (the default), the sidebar is always expanded on desktop and
   * the fold button is hidden. Mobile overlay behavior is always enabled
   * regardless of this prop.
   */
  foldable?: boolean;
  /**
   * A `SidebarLayouts.Rail` shown before the sidebar. With a rail the sidebar
   * always folds, and folding hides the sidebar fully while the rail stays.
   */
  rail?: React.ReactNode;
  /**
   * The rail tab whose sidebar peeks, set through `onPeekChange`. While a
   * railed desktop sidebar is folded, hovering a rail tab wrapped in
   * `SidebarLayouts.RailPeek` shows the panel as a floating card beside the
   * rail; the caller renders that tab's content in it.
   */
  peek?: string | null;
  /** Called with the tab to peek, or `null` when the peek closes. */
  onPeekChange?: (peek: string | null) => void;
  children: React.ReactNode;
}

function SidebarRoot({
  foldable = false,
  rail,
  peek = null,
  onPeekChange,
  children,
}: SidebarRootProps) {
  const { isMobile, isSmallScreen, isMounted } = useScreenSize();
  const { folded, setFolded } = useSidebarState();
  const railed = rail !== undefined;
  const canFold = foldable || railed;

  const closeSidebar = useCallback(() => setFolded(true), [setFolded]);

  const panelRef = useRef<HTMLDivElement>(null);
  const railPeek = useRailPeek({
    enabled:
      railed &&
      folded &&
      isMounted &&
      !isMobile &&
      !isSmallScreen &&
      onPeekChange !== undefined,
    folded,
    peek,
    onPeekChange,
    panelRef,
  });
  const { peeking, docking } = railPeek;

  const overlaid = isMobile || isSmallScreen;
  useEffect(() => {
    const panelElement = panelRef.current;
    if (!overlaid || !panelElement) return;
    const onClick = (event: MouseEvent) => {
      if (
        !(event.target instanceof Element) ||
        event.button !== 0 ||
        event.metaKey ||
        event.ctrlKey ||
        event.shiftKey ||
        event.altKey
      )
        return;
      const link = event.target.closest("a[href]");
      if (!link || !panelElement.contains(link)) return;
      if (link.getAttribute("target") === "_blank") return;
      setFolded(true);
    };
    panelElement.addEventListener("click", onClick);
    return () => panelElement.removeEventListener("click", onClick);
  }, [overlaid, isMobile, isSmallScreen, setFolded]);

  useHotkey("mod+shift+s", () => setFolded((prev) => !prev), {
    enabled: canFold || isMobile || isSmallScreen,
    whileTyping: true,
  });

  useEffect(() => {
    if (!isMounted) return;

    if (isMobile || isSmallScreen) {
      setFolded(true);
    } else if (!canFold) {
      setFolded(false);
    }
  }, [isMounted, isMobile, isSmallScreen, canFold, setFolded]);

  const foldedAttr = String(folded);

  const effectiveFolded = (isMobile || isSmallScreen || canFold) && folded;
  const panelFolded = !railed && effectiveFolded && !peeking;
  const panelHidden =
    railed && !overlaid && effectiveFolded && !peeking && !docking;

  const panel = (
    <SidebarFoldedContext.Provider value={panelFolded}>
      <div
        ref={panelRef}
        className="opal-sidebar-root__inner"
        data-folded={String(panelFolded)}
        inert={panelHidden || undefined}
      >
        {children}
      </div>
    </SidebarFoldedContext.Provider>
  );

  const inner = railed ? (
    <SidebarRailedContext.Provider value={true}>
      <RailPeekContext.Provider value={railPeek}>
        <SidebarFoldedContext.Provider value={true}>
          <div
            className="opal-sidebar-root__inner opal-sidebar-root__rail"
            data-folded="true"
          >
            {rail}
          </div>
        </SidebarFoldedContext.Provider>
      </RailPeekContext.Provider>
      {panel}
    </SidebarRailedContext.Provider>
  ) : (
    panel
  );
  const railedAttr = railed || undefined;

  if (isMobile) {
    return (
      <SidebarFoldableContext.Provider value={true}>
        <div
          className="opal-sidebar-root__overlay"
          data-variant="mobile"
          data-folded={foldedAttr}
          data-railed={railedAttr}
        >
          {inner}
        </div>
        <div
          role="presentation"
          className="opal-sidebar-root__backdrop"
          data-variant="mobile"
          data-folded={foldedAttr}
          onClick={closeSidebar}
        />
      </SidebarFoldableContext.Provider>
    );
  }

  if (isSmallScreen) {
    return (
      <SidebarFoldableContext.Provider value={true}>
        <div className="opal-sidebar-root__spacer" />
        <div
          className="opal-sidebar-root__overlay"
          data-variant="small"
          data-folded={foldedAttr}
          data-railed={railedAttr}
        >
          {inner}
        </div>
        <div
          role="presentation"
          className="opal-sidebar-root__backdrop"
          data-variant="small"
          data-folded={foldedAttr}
          onClick={closeSidebar}
        />
      </SidebarFoldableContext.Provider>
    );
  }

  return (
    <SidebarFoldableContext.Provider value={canFold}>
      <div
        className="opal-sidebar-root__column"
        data-folded={canFold ? foldedAttr : undefined}
        data-railed={railedAttr}
        data-peek={peeking || undefined}
        data-docking={docking || undefined}
        data-peek-closing={railPeek.closing || undefined}
        onPointerLeave={railPeek.onColumnLeave}
      >
        {inner}
      </div>
    </SidebarFoldableContext.Provider>
  );
}

/** The header's branding: a logo factory, or a mark and a wordmark. */
type SidebarHeaderBrandingProps =
  | {
      /**
       * Logo factory. Receives the effective fold state and returns an
       * `IconFunctionComponent` that is rendered at `size={28}` in the topbar.
       */
      renderAppLogo: (folded: boolean) => IconFunctionComponent;
      logo?: never;
      wordmark?: never;
      home?: never;
    }
  | {
      renderAppLogo?: never;
      /** The logo mark, shown in both fold states. */
      logo: React.ReactNode;
      /**
       * The name beside the mark. It fades in place as the sidebar folds,
       * while the fold button, anchored to the row's end, moves with the
       * column's edge. Folded, the fold button takes the mark's place on
       * hover, keyboard focus, or a device without hover. Under a rail the
       * row is the mark and the name only; the rail holds the fold button.
       */
      wordmark: React.ReactNode;
      /**
       * Under a rail, the brand row (the mark and the name) links here, e.g.
       * to the shown window's home. `label` names the link.
       */
      home?: { link: LinkProps; label: string };
    };

type SidebarHeaderProps = SidebarHeaderBrandingProps & {
  /**
   * When `true` (default), the logo is shown in the folded state with a
   * hover-to-reveal fold button. When `false`, only the fold button is shown
   * when folded.
   */
  showLogoWhenFolded?: boolean;
  children?: React.ReactNode;
};

function SidebarHeader(props: SidebarHeaderProps) {
  const { showLogoWhenFolded = true, children } = props;
  const foldable = useContext(SidebarFoldableContext);
  const { folded, setFolded } = useSidebarState();
  const strings = useOpalStrings();
  const toggleFolded = useCallback(
    () => setFolded((prev) => !prev),
    [setFolded]
  );

  const railed = useContext(SidebarRailedContext);
  const foldLabel = folded ? strings.sidebarOpen : strings.sidebarClose;

  const closeButton = useMemo(
    () => (
      <Button
        icon={SvgSidebar}
        prominence="tertiary"
        aria-label={foldLabel}
        tooltip={foldLabel}
        tooltipSide="end"
        size="md"
        onClick={toggleFolded}
      />
    ),
    [folded, foldLabel, toggleFolded]
  );

  if (railed) {
    const RailedLogo = props.renderAppLogo?.(false);
    const railedBrand = (
      <>
        <div className="opal-sidebar-header__mark">{props.logo}</div>
        <div className="opal-sidebar-header__railed-wordmark">
          {props.wordmark}
        </div>
      </>
    );
    return (
      <div className="opal-sidebar-header">
        {RailedLogo && (
          <div className="opal-sidebar-header__topbar">
            <div
              className="opal-sidebar-header__railed-brand"
              style={{ minHeight: SIDEBAR_LOGO_HEIGHT_PX }}
            >
              <RailedLogo size={SIDEBAR_LOGO_HEIGHT_PX} />
            </div>
          </div>
        )}
        {(props.logo || props.wordmark) && (
          <div className="opal-sidebar-header__topbar">
            {props.home ? (
              <a
                {...props.home.link}
                aria-label={props.home.label}
                className="opal-sidebar-header__railed-brand"
                data-home=""
                style={{ minHeight: SIDEBAR_LOGO_HEIGHT_PX }}
              >
                {railedBrand}
              </a>
            ) : (
              <div
                className="opal-sidebar-header__railed-brand"
                style={{ minHeight: SIDEBAR_LOGO_HEIGHT_PX }}
              >
                {railedBrand}
              </div>
            )}
          </div>
        )}
        {children && (
          <div className="opal-sidebar-header__content">{children}</div>
        )}
      </div>
    );
  }

  if (props.renderAppLogo === undefined) {
    return (
      <div className="opal-sidebar-header">
        <div className="opal-sidebar-header__topbar">
          <div
            className="opal-sidebar-header__brand"
            data-foldable={foldable || undefined}
            data-logo-when-folded={showLogoWhenFolded}
            style={
              {
                "--sidebar-logo-size": `${SIDEBAR_LOGO_HEIGHT_PX}px`,
              } as React.CSSProperties
            }
          >
            <div className="opal-sidebar-header__mark">{props.logo}</div>
            <div className="opal-sidebar-header__wordmark">
              {props.wordmark}
            </div>
            {foldable && (
              <div className="opal-sidebar-header__fold-button">
                {closeButton}
              </div>
            )}
          </div>
        </div>
        {children && (
          <div className="opal-sidebar-header__content">{children}</div>
        )}
      </div>
    );
  }

  const Logo = props.renderAppLogo(foldable ? folded : false);
  const logoEl = <Logo size={SIDEBAR_LOGO_HEIGHT_PX} />;

  const foldedLogoButton = (
    <Tooltip tooltip={foldLabel} side="end">
      <Interactive.Stateless
        prominence="tertiary"
        type="button"
        onClick={toggleFolded}
      >
        <Interactive.Container
          type="button"
          size="fit"
          rounding={2}
          aria-label={foldLabel}
        >
          <div
            className="opal-sidebar-header__logo-swap"
            style={{
              height: SIDEBAR_LOGO_HEIGHT_PX,
              width: SIDEBAR_LOGO_HEIGHT_PX,
            }}
          >
            <div className="opal-sidebar-header__logo-rest">{logoEl}</div>
            <div className="opal-sidebar-header__logo-fold">
              {iconWrapper(SvgSidebar, "md", false)}
            </div>
          </div>
        </Interactive.Container>
      </Interactive.Stateless>
    </Tooltip>
  );

  return (
    <div className="opal-sidebar-header">
      <div className="opal-sidebar-header__topbar">
        <div className="opal-sidebar-header__topbar-inner">
          {!foldable ? (
            logoEl
          ) : folded && showLogoWhenFolded ? (
            foldedLogoButton
          ) : folded ? (
            closeButton
          ) : (
            <>
              {logoEl}
              {closeButton}
            </>
          )}
        </div>
      </div>
      {children && (
        <div className="opal-sidebar-header__content">{children}</div>
      )}
    </div>
  );
}

interface SidebarRailProps {
  /**
   * The logo mark at the top of the rail, shown while the sidebar is folded.
   * Hover shows the open button in its place. Unfolded, the close button
   * takes the spot, and the sidebar's header shows the full logo.
   */
  logo?: React.ReactNode;
  /** Bottom items (e.g. a settings tab, the account). */
  footer?: React.ReactNode;
  /** Window tabs, usually `SidebarTab`s with an icon and a string label. */
  children?: React.ReactNode;
}

function SidebarRail({ logo, footer, children }: SidebarRailProps) {
  const { folded, setFolded } = useSidebarState();
  const strings = useOpalStrings();
  const foldLabel = folded ? strings.sidebarOpen : strings.sidebarClose;
  return (
    <div className="opal-sidebar-rail">
      <div
        className="opal-sidebar-rail__logo"
        data-folded={String(folded)}
        style={{ height: SIDEBAR_LOGO_HEIGHT_PX }}
      >
        {folded && <div className="opal-sidebar-rail__mark">{logo}</div>}
        <div
          className="opal-sidebar-rail__fold-button"
          style={{ height: SIDEBAR_LOGO_HEIGHT_PX }}
        >
          <Button
            icon={SvgSidebar}
            prominence="tertiary"
            aria-label={foldLabel}
            tooltip={foldLabel}
            tooltipSide="end"
            size="md"
            onClick={() => setFolded((prev) => !prev)}
          />
        </div>
      </div>
      <div className="opal-sidebar-rail__tabs">{children}</div>
      {footer && <div className="opal-sidebar-rail__footer">{footer}</div>}
    </div>
  );
}

type SidebarRailPeekProps = Omit<
  React.HTMLAttributes<HTMLDivElement>,
  "onPointerEnter" | "onPointerLeave" | "onClickCapture"
> & {
  /** The tab, passed back to `Root`'s `onPeekChange` while it peeks. */
  peekKey: string;
  children: React.ReactNode;
};

/**
 * Wraps a rail tab so that, while the sidebar is folded, hovering it peeks
 * its sidebar. A peeking tab shows the peek in place of its name tooltip;
 * open, the tab keeps the tooltip.
 */
function SidebarRailPeek({
  peekKey,
  children,
  ...props
}: SidebarRailPeekProps) {
  const railPeek = useContext(RailPeekContext);
  const [hovered, setHovered] = useState(false);
  const handlers = railPeek.handlersFor(peekKey);
  return (
    // A tab whose peek cannot open keeps its name tooltip.
    <SidebarLabelTooltipOffContext.Provider
      value={railPeek.enabled && hovered && !railPeek.isBlocked(peekKey)}
    >
      <div
        {...props}
        data-rail-peek={peekKey}
        onPointerEnter={(event) => {
          setHovered(event.pointerType !== "touch");
          handlers.onPointerEnter?.(event);
        }}
        onPointerLeave={() => {
          setHovered(false);
          handlers.onPointerLeave?.();
        }}
        onClickCapture={handlers.onClickCapture}
      >
        {children}
      </div>
    </SidebarLabelTooltipOffContext.Provider>
  );
}

interface SidebarBodyProps {
  /**
   * Unique key to enable scroll position persistence across navigation.
   * (e.g., "admin-sidebar", "app-sidebar").
   */
  scrollKey: string;
  children?: React.ReactNode;
}

function SidebarBody({ scrollKey, children }: SidebarBodyProps) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const contentRef = useRef<HTMLDivElement>(null);
  const pathname = usePathname();

  useEffect(() => {
    const scrollElement = scrollRef.current;
    if (!scrollElement) return;

    const storageKey = `${SCROLL_POSITION_PREFIX}${scrollKey}`;
    const handleScroll = () => {
      sessionStorage.setItem(storageKey, scrollElement.scrollTop.toString());
    };

    scrollElement.addEventListener("scroll", handleScroll, { passive: true });
    return () => scrollElement.removeEventListener("scroll", handleScroll);
  }, [scrollKey]);

  useLayoutEffect(() => {
    const scrollElement = scrollRef.current;
    if (!scrollElement) return;

    const storageKey = `${SCROLL_POSITION_PREFIX}${scrollKey}`;
    const savedPosition = parseInt(
      sessionStorage.getItem(storageKey) || "0",
      10
    );
    scrollElement.scrollTop = savedPosition;
    const content = contentRef.current;
    if (!content || scrollElement.scrollTop >= savedPosition) return;
    const listening = new AbortController();
    const observer = new ResizeObserver(() => {
      scrollElement.scrollTop = savedPosition;
      if (scrollElement.scrollTop >= savedPosition) stop();
    });
    const stop = () => {
      observer.disconnect();
      listening.abort();
    };
    observer.observe(content);
    for (const type of ["wheel", "touchstart", "keydown", "pointerdown"])
      scrollElement.addEventListener(type, stop, {
        passive: true,
        signal: listening.signal,
      });
    return stop;
  }, [pathname, scrollKey]);

  return (
    <ShadowDiv
      variant="mask"
      scrollContainerRef={scrollRef}
      containerClassName="opal-sidebar-body"
      className="opal-sidebar-body__scroll"
    >
      <div ref={contentRef} className="opal-sidebar-body__content">
        {children}
      </div>
      <div className="opal-sidebar-body__spacer" />
    </ShadowDiv>
  );
}

interface SidebarFooterProps {
  children?: React.ReactNode;
}

function SidebarFooter({ children }: SidebarFooterProps) {
  return <div className="opal-sidebar-footer">{children}</div>;
}

interface SidebarSectionProps {
  title?: string | RichStr;
  /** Optional tag at the end of the header, in line with tab `rightChildren`. */
  tag?: BadgeProps;
  /** Optional action shown on hover, e.g. a "+" button. */
  action?: React.ReactNode;
  /** When true, dims the section header to indicate it is unavailable. */
  disabled?: boolean;

  children?: React.ReactNode;
}

function SidebarSection({
  title,
  tag,
  action,
  disabled,
  children,
}: SidebarSectionProps) {
  return (
    <div className="flex flex-col">
      {title ? (
        <Hoverable.Root group="sidebar-section">
          <Disabled disabled={disabled}>
            <div className="opal-sidebar-section__header">
              <div className="opal-sidebar-section__title">
                <Text
                  maxLines={1}
                  overflowTooltip
                  font="secondary-body"
                  color="text-02"
                >
                  {title}
                </Text>
              </div>
              {tag && (
                <div className="opal-sidebar-section__tag">
                  <Badge {...tag} />
                </div>
              )}
              {action && (
                <Hoverable.Item group="sidebar-section">
                  {action}
                </Hoverable.Item>
              )}
            </div>
          </Disabled>
        </Hoverable.Root>
      ) : (
        <Spacer rem={1} />
      )}
      {children}
    </div>
  );
}

function SidebarDivider() {
  return <Divider paddingParallel={2} paddingPerpendicular={2} />;
}

export {
  SidebarRoot as Root,
  SidebarRail as Rail,
  SidebarRailPeek as RailPeek,
  SidebarHeader as Header,
  SidebarBody as Body,
  SidebarFooter as Footer,
  SidebarSection as Section,
  SidebarDivider as Divider,
};
export type { SidebarRootProps, SidebarRailProps, SidebarRailPeekProps };
