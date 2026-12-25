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
import type { LinkProps } from "@opal/navigation";
import {
  Text,
  Button,
  Card,
  Divider,
  ShadowDiv,
  SidebarTab,
  Spacer,
  Badge,
  Tooltip,
  type BadgeProps,
} from "@opal/components";
import { iconWrapper } from "@opal/components/buttons/icon-wrapper";
import { Content } from "@opal/layouts/content/components";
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
const SIDEBAR_LOGO_HEIGHT_PX = 24;
/** The height of the sidebar's brand row, set on the railed column. */
const BRAND_HEIGHT_VAR = "--sidebar-brand-height";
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
  /** Closes the peek at once; the next hover opens it again. */
  dismiss: () => void;
  /** Opens the peek at once, without a hover. */
  open: (key: string) => void;
  /** Drops a hover that has not opened its peek yet. */
  cancelOpen: () => void;
}

const RailPeekContext = createContext<RailPeek>({
  enabled: false,
  peeking: false,
  docking: false,
  closing: false,
  handlersFor: () => ({}),
  isBlocked: () => false,
  onColumnLeave: undefined,
  dismiss: () => {},
  open: () => {},
  cancelOpen: () => {},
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

  // Closing fades the card out, then ends the peek, so its content stays
  // until the card is gone. A hover back onto the peek cancels the fade,
  // unless the user dismissed it (Escape).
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

  // Set below; the fade's end hands back to it while something holds the
  // peek open.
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
        // Something opened during the fade (a search dialog): keep the
        // peek and close it once that is gone.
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
      // A fading card takes no pointer events, so its bounds tell a return.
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
    // Touch has no pointer to leave with: a tap outside the sidebar closes
    // the peek.
    const onPointerDown = (event: PointerEvent) => {
      if (event.pointerType !== "touch") return;
      const target = event.target;
      if (
        !(target instanceof Element) ||
        target.closest(".opal-sidebar-rail") ||
        panelRef.current?.contains(target) ||
        holdsOpen()
      )
        return;
      fadeOut();
    };
    document.addEventListener("pointermove", onPointerMove);
    document.addEventListener("pointerdown", onPointerDown);
    return () => {
      document.removeEventListener("pointermove", onPointerMove);
      document.removeEventListener("pointerdown", onPointerDown);
    };
  }, [peeking, keepPeek, closePeekLater, fadeOut, holdsOpen, panelRef]);

  const handlersFor = useCallback(
    (key: string): RailPeekHandlers =>
      enabled
        ? {
            onPointerEnter: (event) => {
              if (event.pointerType === "touch") return;
              keepPeek();
              window.clearTimeout(openTimer.current);
              // A switch would unmount what holds this peek open, such as a
              // field the user is typing in.
              if (peek !== null && peek !== key && holdsOpen()) return;
              openTimer.current = window.setTimeout(
                () => {
                  // Something may hold the peek by now (a rename begun
                  // during the delay).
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

  // Unfolding while peeking docks the peek: the card stays on screen and
  // settles into the open sidebar as the column widens, keeping the peeked
  // content until it is done. A ref too, so the effect below sees it at once.
  // A count, not a flag: each unfold restarts the timer below, even when an
  // earlier dock had not settled.
  const [docking, setDocking] = useState(0);
  const dockingRef = useRef(false);
  const wasPeekingRef = useRef(false);
  useLayoutEffect(() => {
    if (wasPeekingRef.current && !folded) {
      // A close scheduled or fading just before the unfold would end the
      // peek mid-dock.
      window.clearTimeout(closeTimer.current);
      closeTimer.current = undefined;
      cancelFade(true);
      dockingRef.current = true;
      setDocking((count) => count + 1);
    } else if (folded && dockingRef.current) {
      // Refolding mid-dock ends the dock, so the card leaves the column.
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
    // A pending open, switch or close would act on a later peek without a
    // new hover, even mid-dock.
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
      // Focus in the card would go with it; return it to the peek's tab.
      const focused = document.activeElement;
      if (peek !== null && focused && panelRef.current?.contains(focused)) {
        document
          .querySelector<HTMLElement>(
            `[data-rail-peek-tab="${CSS.escape(peek)}"] :is(a, button)`
          )
          ?.focus();
      }
      fadeOut(true);
    },
    { enabled: peeking, whileTyping: true }
  );

  // Read at render, when the pointer enters the tab; the hover handler checks
  // the same rule before it switches.
  const isBlocked = useCallback(
    (key: string) => enabled && peek !== null && peek !== key && holdsOpen(),
    [enabled, peek, holdsOpen]
  );

  const cancelOpen = useCallback(
    () => window.clearTimeout(openTimer.current),
    []
  );

  return {
    enabled,
    peeking,
    docking: docking > 0,
    closing,
    handlersFor,
    isBlocked,
    onColumnLeave: enabled ? closePeekLater : undefined,
    dismiss: () => fadeOut(true),
    open: (key) => {
      if (!enabled) return;
      window.clearTimeout(openTimer.current);
      keepPeek();
      cancelFade(true);
      onPeekChange?.(key);
    },
    cancelOpen,
  };
}

const SidebarFoldableContext = createContext(false);

const SidebarRailedContext = createContext(false);
/** On a small screen with a `Root` that peeks, the sidebar cannot stay open
 * beside the page, so the rail's fold button opens a peek, not the overlay. */
const SidebarRailPeekOnlyContext = createContext(false);

/** Whether the last sidebar mounted was an overlay. A page change can mount
 * another `SidebarRoot`; only a change of screen size closes the overlay. */
let lastOverlaid: boolean | undefined;
/** The fold state the user set at full width, kept while an overlay shows:
 * folding and opening the overlay must not change it. */
let foldedAtFullWidth: boolean | undefined;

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

  // Peeking: only a folded, railed sidebar beside the page (desktop and
  // small screens), where there is a pointer to hover with and room beside
  // the rail.
  const panelRef = useRef<HTMLDivElement>(null);
  const railPeek = useRailPeek({
    enabled:
      railed && folded && isMounted && !isMobile && onPeekChange !== undefined,
    folded,
    peek,
    onPeekChange,
    panelRef,
  });
  const { peeking, docking, cancelOpen } = railPeek;
  // A peek covers the page as the open overlay does, so it takes the same
  // backdrop. The pointer passes through it: leaving the rail and the panel
  // closes the peek.
  const peekBackdrop = peeking && !railPeek.closing;

  // On the overlays, picking a page in the panel closes the sidebar, so the
  // page is not left under the backdrop: an open overlay folds and a peek
  // ends. A rail tab only switches the panel.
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
      cancelOpen();
      onPeekChange?.(null);
    };
    panelElement.addEventListener("click", onClick);
    return () => panelElement.removeEventListener("click", onClick);
  }, [overlaid, isMobile, isSmallScreen, setFolded, onPeekChange, cancelOpen]);

  // ⌘⇧S / Ctrl+Shift+S folds the sidebar wherever it can fold: a foldable column,
  // or the overlay that small screens force on every sidebar. Only a
  // non-foldable sidebar at full width ignores it. It works while the user
  // types too: no text field uses the shortcut, so it always means the
  // sidebar.
  useHotkey("mod+shift+s", () => setFolded((prev) => !prev), {
    enabled: canFold || isMobile || isSmallScreen,
    whileTyping: true,
  });

  useEffect(() => {
    // Before mount the screen size reports desktop. Act on the real size only,
    // or every mount unfolds the overlay on mobile and small screens.
    if (!isMounted) return;

    const nowOverlaid = isMobile || isSmallScreen;
    if (nowOverlaid) {
      // The overlay hides the page behind it, so it starts closed. One that
      // the user opened stays open across a page change that mounts another
      // sidebar, such as between the app and the admin panel.
      if (lastOverlaid !== true) {
        setFolded((prev) => {
          foldedAtFullWidth = prev;
          return true;
        });
      }
    } else if (!canFold) {
      setFolded(false);
    } else if (lastOverlaid === true && foldedAtFullWidth !== undefined) {
      setFolded(foldedAtFullWidth);
    }
    lastOverlaid = nowOverlaid;
  }, [isMounted, isMobile, isSmallScreen, canFold, setFolded]);

  const foldedAttr = String(folded);

  // The overlays always fold; a desktop column only folds when `foldable`.
  // Tabs read this derived value, not the app-wide raw state, so tabs outside
  // a sidebar (and inside a non-foldable one) never collapse.
  const effectiveFolded = (isMobile || isSmallScreen || canFold) && folded;
  // A peek shows the panel open, over the page, while the sidebar stays folded.
  // Under a rail the column clips the panel away whole, so its contents never
  // fold.
  const panelFolded = !railed && effectiveFolded && !peeking;
  // Its unfolded rows would otherwise keep their actions in the tab order. The
  // overlays hide through `visibility` instead, which leaves a host-shown fold
  // button usable.
  const panelHidden =
    railed && !overlaid && effectiveFolded && !peeking && !docking;

  // The same value in two forms: context for the parts that need JS (the
  // folded-only tooltip), and `data-folded` for the parts CSS can do on its
  // own. The attribute lets descendants restyle without re-rendering.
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

  // The rail is a second, always-folded sidebar inner beside the panel, so its
  // tabs show icons with label tooltips.
  const inner = railed ? (
    <SidebarRailedContext.Provider value={true}>
      <RailPeekContext.Provider value={railPeek}>
        <SidebarFoldedContext.Provider value={true}>
          <SidebarRailPeekOnlyContext.Provider
            value={isSmallScreen && onPeekChange !== undefined}
          >
            <div
              className="opal-sidebar-root__inner opal-sidebar-root__rail"
              data-folded="true"
            >
              {rail}
            </div>
          </SidebarRailPeekOnlyContext.Provider>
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
        <div className="opal-sidebar-root__spacer" data-variant="mobile" />
        <div
          className="opal-sidebar-root__overlay"
          data-variant="mobile"
          data-folded={foldedAttr}
          data-railed={railedAttr}
          // Closed, the overlay is off screen and leaves the tab order
          // through `visibility` (styles.css), not `inert`: a host can still
          // show the fold button, as the desktop app does.
        >
          {inner}
        </div>
        <div
          // Pointer convenience only — the fold button dismisses via keyboard.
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
        <div className="opal-sidebar-root__spacer" data-variant="small" />
        <div
          className="opal-sidebar-root__overlay"
          data-variant="small"
          data-folded={foldedAttr}
          data-railed={railedAttr}
          data-peek={peeking || undefined}
          data-docking={docking || undefined}
          data-peek-closing={railPeek.closing || undefined}
          onPointerLeave={railPeek.onColumnLeave}
        >
          {inner}
        </div>
        <div
          // Pointer convenience only — the fold button dismisses via keyboard.
          role="presentation"
          className="opal-sidebar-root__backdrop"
          data-variant="small"
          data-folded={String(folded && !peekBackdrop)}
          data-peek={(folded && peekBackdrop) || undefined}
          onClick={closeSidebar}
        />
      </SidebarFoldableContext.Provider>
    );
  }

  return (
    <SidebarFoldableContext.Provider value={canFold}>
      <div className="opal-sidebar-root__spacer" data-variant="desktop" />
      {railed && (
        <div
          role="presentation"
          className="opal-sidebar-root__backdrop"
          data-variant="desktop"
          data-folded={String(!peekBackdrop)}
          data-peek
        />
      )}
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

/** The brand row whose height each railed column shows now. */
const railBrandPublisher = new WeakMap<HTMLElement, HTMLElement>();

/**
 * Publishes the brand row's height on the railed column, so the rail's top
 * slot is as tall and the rail's tabs start level with the sidebar's. A
 * hidden header (a kept page) measures zero and publishes nothing. When the
 * header that published the value goes, the value goes too, and the slot
 * falls back to the logo height. A hidden header that goes does not remove
 * the value of the header on show.
 */
function useRailBrandHeight(brand: HTMLElement | null) {
  useLayoutEffect(() => {
    const host = brand?.closest<HTMLElement>("[data-railed]");
    if (!brand || !host) return;

    const update = () => {
      const { height } = brand.getBoundingClientRect();
      if (height > 0) {
        host.style.setProperty(BRAND_HEIGHT_VAR, `${height}px`);
        railBrandPublisher.set(host, brand);
      }
    };
    update();

    const observer = new ResizeObserver(update);
    observer.observe(brand);
    return () => {
      observer.disconnect();
      if (railBrandPublisher.get(host) === brand) {
        railBrandPublisher.delete(host);
        host.style.removeProperty(BRAND_HEIGHT_VAR);
      }
    };
  }, [brand]);
}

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
  const [railedBrandRow, setRailedBrandRow] = useState<HTMLElement | null>(
    null
  );
  useRailBrandHeight(railedBrandRow);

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
              ref={setRailedBrandRow}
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
                ref={setRailedBrandRow}
                aria-label={props.home.label}
                className="opal-sidebar-header__railed-brand"
                data-home=""
                style={{ minHeight: SIDEBAR_LOGO_HEIGHT_PX }}
              >
                {railedBrand}
              </a>
            ) : (
              <div
                ref={setRailedBrandRow}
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
            // Folded without the logo, the fold button stays shown.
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

  // Folded: the logo *is* the unfold control. The fold icon swaps in on hover
  // (and on keyboard focus), but the button underneath never changes, so the
  // sidebar can still be opened where there is no hover to reveal anything —
  // touch devices and keyboard navigation.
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
  /**
   * The sidebar that peeks while the pointer is on the rail outside a
   * `RailPeek` tab, usually the window shown. Without it, only the tabs peek.
   */
  peekKey?: string;
}

function SidebarRail({ logo, footer, children, peekKey }: SidebarRailProps) {
  const { folded, setFolded } = useSidebarState();
  const railPeek = useContext(RailPeekContext);
  const peekOnly = useContext(SidebarRailPeekOnlyContext);
  const strings = useOpalStrings();
  // The button reverses what shows: a peek counts as an open sidebar.
  const shown = !folded || (peekOnly && railPeek.peeking && !railPeek.closing);
  const foldLabel = shown ? strings.sidebarClose : strings.sidebarOpen;
  const handlers = peekKey !== undefined ? railPeek.handlersFor(peekKey) : {};
  return (
    // A tab inside takes the pointer for its own sidebar; the rest of the
    // rail peeks `peekKey`.
    <div
      className="opal-sidebar-rail"
      data-rail-peek={peekKey}
      onPointerEnter={handlers.onPointerEnter}
      onPointerLeave={handlers.onPointerLeave}
    >
      {/* Folded, the fold button sits over the mark and shows on hover or
          keyboard focus. Unfolded, it shows alone. */}
      <div
        className="opal-sidebar-rail__logo"
        data-folded={String(folded)}
        // As tall as the sidebar's brand row (a name, a "powered by" line), so
        // the tabs of the rail and of the sidebar start level.
        style={{
          height: `var(${BRAND_HEIGHT_VAR}, ${SIDEBAR_LOGO_HEIGHT_PX}px)`,
        }}
      >
        {folded && <div className="opal-sidebar-rail__mark">{logo}</div>}
        <div
          className="opal-sidebar-rail__fold-button"
          style={{ height: SIDEBAR_LOGO_HEIGHT_PX }}
        >
          <SidebarTab
            folded
            icon={SvgSidebar}
            onClick={() => {
              if (!peekOnly) setFolded((prev) => !prev);
              else if (!folded) setFolded(true);
              else if (shown) railPeek.dismiss();
              else if (peekKey !== undefined) railPeek.open(peekKey);
            }}
          >
            {foldLabel}
          </SidebarTab>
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
  /**
   * The tab does not peek and keeps its name tooltip. Use it, and not a
   * different wrapper, for a tab that peeks only some of the time: the tab
   * inside then stays mounted when that changes.
   */
  disabled?: boolean;
  children: React.ReactNode;
};

/**
 * Wraps a rail tab so that, while the sidebar is folded, hovering it peeks
 * its sidebar. A peeking tab shows the peek in place of its name tooltip;
 * open, the tab keeps the tooltip.
 */
function SidebarRailPeek({
  peekKey,
  disabled = false,
  children,
  ...props
}: SidebarRailPeekProps) {
  const railPeek = useContext(RailPeekContext);
  // The peek replaces the name only under a pointer: keyboard focus, which
  // opens no peek, keeps the tooltip.
  const [hovered, setHovered] = useState(false);
  const handlers = railPeek.handlersFor(peekKey);
  return (
    // A tab whose peek cannot open keeps its name tooltip.
    <SidebarLabelTooltipOffContext.Provider
      value={
        !disabled && railPeek.enabled && hovered && !railPeek.isBlocked(peekKey)
      }
    >
      <div
        {...props}
        data-rail-peek={disabled ? undefined : peekKey}
        // The rail has the same peek key; Escape returns focus to the tab.
        data-rail-peek-tab={disabled ? undefined : peekKey}
        onPointerEnter={(event) => {
          setHovered(event.pointerType !== "touch");
          if (!disabled) handlers.onPointerEnter?.(event);
        }}
        onPointerLeave={() => {
          setHovered(false);
          if (!disabled) handlers.onPointerLeave?.();
        }}
        onClickCapture={disabled ? undefined : handlers.onClickCapture}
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
    // Content still loading (rows not in yet) clamps the position; retry as
    // it grows, until reached or the user scrolls.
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
  }, [scrollKey]);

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

/** A section header's action: an icon button the size of a tab's buttons.
 * Its keys are Button props, so the section spreads it onto the Button. */
interface SidebarSectionAction {
  icon: IconFunctionComponent;
  /** Accessible name, also shown as the tooltip. */
  "aria-label": string;
  onClick: () => void;
  /** `"hover"` while what the action opened, such as a modal, is open: the
   * button then stays visible and shows its hover state. */
  interaction?: "rest" | "hover";
  ref?: React.Ref<HTMLElement>;
}

interface SidebarSectionProps {
  title?: string | RichStr;
  /** Optional tag at the end of the header, in line with tab `rightChildren`. */
  tag?: BadgeProps;
  /** Optional icon button shown on hover, e.g. a "+" button. */
  action?: SidebarSectionAction;
  /** Content drawn in the header row in place of the title, tag, action and
   * `disabled` dimming, e.g. a search field that the action opens. The row
   * keeps its spacing. */
  header?: React.ReactNode;
  /** When true, dims the section header to indicate it is unavailable. */
  disabled?: boolean;

  children?: React.ReactNode;
}

function SidebarSection({
  title,
  tag,
  action,
  header,
  disabled,
  children,
}: SidebarSectionProps) {
  return (
    <div className="flex flex-col">
      {header ? (
        <div className="opal-sidebar-section__header">{header}</div>
      ) : title ? (
        <Hoverable.Root
          group="sidebar-section"
          interaction={action?.interaction ?? "rest"}
        >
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
                  {/* sm, as the buttons of a tab below it, so their icons
                    are one size and in one column. */}
                  <div className="opal-sidebar-section__action">
                    <Button
                      {...action}
                      tooltip={action["aria-label"]}
                      prominence="tertiary"
                      size="sm"
                    />
                  </div>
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

interface SidebarEmptyProps {
  /** The icon of what the section lists. */
  icon: IconFunctionComponent;
  /** How to add the first row, and what shows here then. It can wrap. */
  message: string | RichStr;
  /** Optional control below the message, e.g. a retry button. */
  children?: React.ReactNode;
}

/** The body of a section that has no rows: a dashed card with the message. */
function SidebarEmpty({ icon, message, children }: SidebarEmptyProps) {
  return (
    <div className="opal-sidebar-empty">
      <Card color="transparent" border="dashed" padding={2} rounding={3}>
        <Content
          font="secondary-body"
          icon={icon}
          title={message}
          titleColor="text-02"
        />
      </Card>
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
  SidebarEmpty as Empty,
  SidebarDivider as Divider,
};
export type { SidebarRootProps, SidebarRailProps, SidebarRailPeekProps };
