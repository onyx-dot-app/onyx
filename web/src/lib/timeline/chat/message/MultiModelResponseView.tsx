"use client";

import {
  useState,
  useMemo,
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
} from "react";
import { FullChatState } from "@/lib/timeline/chat/message/messageComponents/types";
import { Message } from "@/app/app/types";
import { LlmManager } from "@/lib/hooks";
import MultiModelPanel from "@/lib/timeline/chat/message/MultiModelPanel";
import { MultiModelResponse } from "@/lib/timeline/chat/message/types";
import { setPreferredResponse } from "@/app/app/services/lib";
import {
  applyPreferredResponse,
  setMostVisibleResponseId,
} from "@/lib/timeline/chat/message/multiModel";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import useScreenSize from "@/hooks/useScreenSize";
import { cn, prefersReducedMotion } from "@opal/utils";
import { useSWRConfig } from "swr";
import { CHAT_COLUMN_WIDTH } from "@/lib/chat/layout";
import { SWR_KEYS } from "@/lib/swr-keys";
import { useIsSharedChat } from "@/lib/chat/hooks";

export interface MultiModelResponseViewProps {
  responses: MultiModelResponse[];
  replay?: { nodeId: number; run: number };
  chatState: FullChatState;
  llmManager: LlmManager | null;
  parentMessage?: Message | null;
  otherMessagesCanSwitchTo?: number[];
  onMessageSelection?: (nodeId: number) => void;
  /** Called whenever the set of hidden panel indices changes */
  onHiddenPanelsChange?: (hidden: Set<number>) => void;
  // Blocks picking while a send is in flight, so an explicit pick can't race
  // the send's preference write and strand it off the backend mainline.
  selectionDisabled?: boolean;
  /** Show each answer's footer at all times (the latest turn). */
  alwaysShowFooter?: boolean;
  /** Hide each answer's footer and timestamp while the turn is in progress. */
  hideFooter?: boolean;
}

/** Fades the last 6rem of a panel that has more content below the fold. */
const PANEL_FADE_MASK =
  "linear-gradient(to bottom, black calc(100% - 6rem), transparent 100%)";

const PEEK_W = 64;
const SELECTION_PANEL_W = 400;
const HIDDEN_PANEL_W = 220;
const GEN_PANEL_W_2 = 720;
const GEN_PANEL_W_3 = 436;
const PANEL_GAP = 24;
// Minimum panel width. Below it the interactive layout drops to the carousel, the shared view scrolls
const MIN_PANEL_W = 300;
const NARROW_CAROUSEL_GAP = 4;

/**
 * Renders N model responses side-by-side with two layout modes:
 *
 * **Generation mode** — equal-width panels in a horizontally-scrollable row.
 * Panel width is determined by the number of visible (non-hidden) panels.
 *
 * **Selection mode** — activated when the user clicks a panel to mark it as
 * preferred. All panels (including hidden ones) sit in a fixed-width carousel
 * track. A CSS `translateX` transform slides the track so the preferred panel
 * is centered in the viewport; the other panels peek in from the edges through
 * a mask gradient. Non-preferred visible panels are height-capped to the
 * preferred panel's measured height, dimmed at 50% opacity, and receive a
 * bottom fade-out overlay.
 *
 * Hidden panels render as a compact header-only strip at `HIDDEN_PANEL_W` in
 * both modes and are excluded from layout width calculations.
 *
 * Horizontal clipping uses `overflow-x: clip`, never `hidden`: clip creates no
 * scrollport, so the panels' sticky headers keep binding to the chat scroller.
 */
export default function MultiModelResponseView({
  responses,
  replay,
  chatState,
  llmManager,
  parentMessage,
  otherMessagesCanSwitchTo,
  onMessageSelection,
  onHiddenPanelsChange,
  selectionDisabled = false,
  alwaysShowFooter = false,
  hideFooter = false,
}: MultiModelResponseViewProps) {
  // A shared chat is read-only: every response stays equal-width and fully
  // visible (no selection carousel), select/hide interactions are disabled,
  // and nothing persists. The preferred response is still marked.
  const readOnly = useIsSharedChat();
  // preferredIndex mirrors the tree's preferred_response_id, which the backend
  // pairs with latest_child: it marks the response the flow continued through.
  // A turn never picked from (e.g. a final multi-model turn) stays unhighlighted.
  const preferredId = parentMessage?.preferredResponseId;
  const preferredIndexFromTree =
    preferredId == null
      ? null
      : (responses.find((r) => r.messageId === preferredId)?.modelIndex ??
        null);
  const [preferredIndex, setPreferredIndex] = useState<number | null>(
    preferredIndexFromTree
  );
  const lastTreeIndexRef = useRef(preferredIndexFromTree);
  // Re-sync when the preference lands after mount (session hydration, or the
  // implicit pick made at send time), scrolling an off-screen pick into view.
  // Deselect's animation owns clearing, so only non-null values sync in.
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- scrolls the chat scroller to the tree's preferred panel when that preference changes
  useEffect(() => {
    if (lastTreeIndexRef.current === preferredIndexFromTree) return;
    lastTreeIndexRef.current = preferredIndexFromTree;
    if (preferredIndexFromTree == null) return;
    setPreferredIndex(preferredIndexFromTree);
    const el = panelElsRef.current.get(preferredIndexFromTree);
    // Scroll only the chat container. scrollIntoView would also scroll the
    // carousel's overflow-hidden track, permanently offsetting its transform
    // centering (see BuildMessageList and CommandMenu for the same choice).
    const scroller = el?.closest("[data-chat-scroll]") as HTMLElement | null;
    if (!el || !scroller) return;
    const elRect = el.getBoundingClientRect();
    const scRect = scroller.getBoundingClientRect();
    if (elRect.bottom < scRect.top || elRect.top > scRect.bottom) {
      scroller.scrollTo({
        top: scroller.scrollTop + elRect.top - scRect.top - 16,
        behavior: prefersReducedMotion() ? "auto" : "smooth",
      });
    }
  }, [preferredIndexFromTree]);
  const parentNodeId = parentMessage?.nodeId;
  const [hiddenChoices, setHiddenPanels] = useState<Set<number>>(new Set());
  const replayIndex =
    replay && responses.find((r) => r.nodeId === replay.nodeId)?.modelIndex;
  const hiddenPanels = useMemo(() => {
    if (replayIndex === undefined || !hiddenChoices.has(replayIndex))
      return hiddenChoices;
    const visibleDuringReplay = new Set(hiddenChoices);
    visibleDuringReplay.delete(replayIndex);
    return visibleDuringReplay;
  }, [hiddenChoices, replayIndex]);
  const [selectionEntered, setSelectionEntered] = useState(
    () => preferredIndex !== null
  );
  // Tracks the deselect animation timeout so it can be cancelled if the user
  // re-selects a panel during the 450ms animation window.
  const deselectTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const [selectionExiting, setSelectionExiting] = useState(false);
  // Measures the root container so the layout can drop to the one-at-a-time
  // carousel when the panels can't all fit side by side.
  const [containerW, setContainerW] = useState(0);
  const [rootEl, setRootEl] = useState<HTMLDivElement | null>(null);

  // Measures the overflow-hidden carousel container for responsive preferred-panel sizing.
  const trackContainerElRef = useRef<HTMLDivElement | null>(null);
  // Also feeds the container-width measurement: every layout branch must keep
  // containerW live, or a resize can never switch back to the carousel.
  const trackContainerRef = useCallback((el: HTMLDivElement | null) => {
    trackContainerElRef.current = el;
    setRootEl(el);
  }, []);

  // Measures the preferred panel's height to cap non-preferred panels in selection mode.
  const [preferredPanelHeight, setPreferredPanelHeight] = useState<
    number | null
  >(null);
  const [preferredPanelEl, setPreferredPanelEl] =
    useState<HTMLDivElement | null>(null);
  // Refs to each panel wrapper: deselect height animation, overflow capping,
  // and the late-pick scroll all read this map.
  const panelElsRef = useRef<Map<number, HTMLDivElement>>(new Map());
  const setPanelEl = useCallback(
    (modelIndex: number, el: HTMLDivElement | null) => {
      if (el) {
        panelElsRef.current.set(modelIndex, el);
      } else {
        panelElsRef.current.delete(modelIndex);
      }
    },
    []
  );

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- ResizeObserver that tracks the root width, measured before paint so the layout choice never flashes
  useLayoutEffect(() => {
    if (!rootEl) return;
    const ro = new ResizeObserver(([entry]) => {
      setContainerW(entry?.contentRect.width ?? 0);
    });
    ro.observe(rootEl);
    setContainerW(rootEl.offsetWidth);
    return () => ro.disconnect();
  }, [rootEl]);

  // Tracks which non-preferred panels overflow the preferred height cap.
  // Measured via useLayoutEffect after maxHeight is applied to the DOM —
  // ref callbacks fire before layout and can't reliably detect overflow.
  const [overflowingPanels, setOverflowingPanels] = useState<Set<number>>(
    new Set()
  );

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- measures which panel DOM nodes overflow the preferred panel height
  useLayoutEffect(() => {
    if (preferredPanelHeight == null || preferredIndex === null) return;
    const next = new Set<number>();
    panelElsRef.current.forEach((el, idx) => {
      if (idx === preferredIndex || hiddenPanels.has(idx)) return;
      if (el.scrollHeight > el.clientHeight) next.add(idx);
    });
    setOverflowingPanels((prev) => {
      if (prev.size === next.size && Array.from(prev).every((v) => next.has(v)))
        return prev;
      return next;
    });
  }, [preferredPanelHeight, preferredIndex, hiddenPanels, responses]);

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- ResizeObserver that tracks the preferred panel height, measured before paint
  useLayoutEffect(() => {
    if (!preferredPanelEl) {
      setPreferredPanelHeight(null);
      return;
    }
    const ro = new ResizeObserver(([entry]) => {
      setPreferredPanelHeight(entry?.contentRect.height ?? 0);
    });
    ro.observe(preferredPanelEl);
    setPreferredPanelHeight(preferredPanelEl.offsetHeight);
    return () => ro.disconnect();
  }, [preferredPanelEl]);

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- clears the deselect timer on unmount
  useEffect(() => {
    return () => {
      if (deselectTimeoutRef.current !== null) {
        clearTimeout(deselectTimeoutRef.current);
        deselectTimeoutRef.current = null;
      }
    };
  }, []);

  const isGenerating = useMemo(
    () => responses.some((r) => r.isGenerating),
    [responses]
  );

  const visibleResponses = useMemo(
    () => responses.filter((r) => !hiddenPanels.has(r.modelIndex)),
    [responses, hiddenPanels]
  );

  // Carousel below the small-screen breakpoint (one step above the sidebar
  // collapse) and whenever the column cannot fit every panel side by side.
  // Outranks selection mode, a preference change never swaps it out.
  const { isSmallScreen } = useScreenSize();
  const requiredSideBySideW =
    visibleResponses.length * MIN_PANEL_W +
    hiddenPanels.size * HIDDEN_PANEL_W +
    (responses.length - 1) * PANEL_GAP;
  const showNarrowCarousel =
    !readOnly &&
    responses.length > 1 &&
    containerW > 0 &&
    (isSmallScreen || containerW < requiredSideBySideW);

  const toggleVisibility = useCallback(
    (modelIndex: number) => {
      setHiddenPanels((prev) => {
        const next = new Set(prev);
        if (next.has(modelIndex)) {
          next.delete(modelIndex);
        } else {
          // Don't hide the last visible panel
          const visibleCount = responses.length - next.size;
          if (visibleCount <= 1) return prev;
          next.add(modelIndex);
        }
        onHiddenPanelsChange?.(next);
        return next;
      });
    },
    [responses.length, onHiddenPanelsChange]
  );

  const { mutate: mutateCache } = useSWRConfig();
  const updateSessionMessageTree = useChatSessionStore(
    (state) => state.updateSessionMessageTree
  );
  const currentSessionId = useChatSessionStore(
    (state) => state.currentSessionId
  );

  const handleSelectPreferred = useCallback(
    (modelIndex: number) => {
      if (isGenerating || selectionDisabled) return;

      // Cancel any pending deselect animation so it doesn't overwrite this selection
      if (deselectTimeoutRef.current !== null) {
        clearTimeout(deselectTimeoutRef.current);
        deselectTimeoutRef.current = null;
        setSelectionExiting(false);
      }

      // Only freeze scroll when entering selection mode for the first time.
      // When switching preferred within selection mode, panels are already
      // capped and the track just slides — no height changes to worry about.
      const alreadyInSelection = preferredIndex !== null;
      if (!alreadyInSelection && !showNarrowCarousel) {
        const scrollContainer = trackContainerElRef.current?.closest(
          "[data-chat-scroll]"
        ) as HTMLElement | null;
        const scrollTop = scrollContainer?.scrollTop ?? 0;
        if (scrollContainer) scrollContainer.style.overflow = "hidden";

        setTimeout(() => {
          if (scrollContainer) {
            scrollContainer.scrollTop = scrollTop;
            requestAnimationFrame(() => {
              requestAnimationFrame(() => {
                if (scrollContainer) {
                  scrollContainer.scrollTop = scrollTop;
                  scrollContainer.style.overflow = "";
                }
              });
            });
          }
        }, 450);
      }

      setPreferredIndex(modelIndex);
      const response = responses.find((r) => r.modelIndex === modelIndex);
      if (!response) return;

      if (parentMessage?.messageId && response.messageId && currentSessionId) {
        const save = setPreferredResponse(
          parentMessage.messageId,
          response.messageId
        );
        useChatSessionStore.getState().trackBranchSave(currentSessionId, save);
        void save
          .then((saved) => {
            if (!saved.ok) {
              throw new Error(
                `Preferred response selection failed: ${saved.status}`
              );
            }
            return mutateCache(SWR_KEYS.chatSessionStatus(currentSessionId));
          })
          .catch((err) =>
            console.error("Failed to persist preferred response:", err)
          );

        const tree = useChatSessionStore
          .getState()
          .sessions.get(currentSessionId)?.messageTree;
        const updated =
          tree && applyPreferredResponse(tree, parentMessage.nodeId, response);
        if (updated) {
          updateSessionMessageTree(currentSessionId, updated);
        }
      }
    },
    [
      isGenerating,
      selectionDisabled,
      responses,
      preferredIndex,
      showNarrowCarousel,
      parentMessage,
      currentSessionId,
      updateSessionMessageTree,
      mutateCache,
    ]
  );

  // NOTE: Deselect only clears the local tree — no backend call to clear
  // preferred_response_id. The SetPreferredResponseRequest model doesn't
  // accept null. A backend endpoint for clearing preference would be needed
  // if deselect should persist across reloads.
  const clearPreferredInTree = useCallback(() => {
    if (!parentMessage || !currentSessionId) return;
    const tree = useChatSessionStore
      .getState()
      .sessions.get(currentSessionId)?.messageTree;
    const updated =
      tree && applyPreferredResponse(tree, parentMessage.nodeId, null);
    if (updated) {
      updateSessionMessageTree(currentSessionId, updated);
    }
  }, [parentMessage, currentSessionId, updateSessionMessageTree]);

  const handleDeselectPreferred = useCallback(() => {
    // The carousel keeps every card in place, so the chip just toggles off.
    // None of the selection layout's exit choreography applies.
    if (showNarrowCarousel) {
      setPreferredIndex(null);
      clearPreferredInTree();
      return;
    }

    const scrollContainer = trackContainerElRef.current?.closest(
      "[data-chat-scroll]"
    ) as HTMLElement | null;

    // Animate panels back to equal positions, then clear preferred after transition
    setSelectionExiting(true);
    setSelectionEntered(false);
    deselectTimeoutRef.current = setTimeout(() => {
      deselectTimeoutRef.current = null;
      const scrollTop = scrollContainer?.scrollTop ?? 0;
      if (scrollContainer) scrollContainer.style.overflow = "hidden";

      // Before clearing state, animate each capped panel's height from
      // its current clientHeight to its natural scrollHeight.
      const animations: Animation[] = [];
      panelElsRef.current.forEach((el, modelIndex) => {
        if (modelIndex === preferredIndex) return;
        if (hiddenPanels.has(modelIndex)) return;
        const from = el.clientHeight;
        const to = el.scrollHeight;
        if (to <= from) return;
        // Lock current height, remove maxHeight cap, then animate
        el.style.maxHeight = `${from}px`;
        el.style.overflow = "clip";
        const anim = el.animate(
          [{ maxHeight: `${from}px` }, { maxHeight: `${to}px` }],
          {
            duration: prefersReducedMotion() ? 0 : 350,
            easing: "cubic-bezier(0.2, 0, 0, 1)",
            fill: "forwards",
          }
        );
        animations.push(anim);
        anim.onfinish = () => {
          el.style.maxHeight = "";
          el.style.overflow = "";
        };
      });

      setSelectionExiting(false);
      setPreferredIndex(null);

      // Restore scroll after animations + React settle
      const restoreScroll = () => {
        requestAnimationFrame(() => {
          if (scrollContainer) {
            scrollContainer.scrollTop = scrollTop;
            scrollContainer.style.overflow = "";
          }
        });
      };

      if (animations.length > 0) {
        Promise.all(animations.map((a) => a.finished))
          .then(restoreScroll)
          .catch(restoreScroll);
      } else {
        restoreScroll();
      }

      clearPreferredInTree();
    }, 450);
  }, [showNarrowCarousel, clearPreferredInTree, preferredIndex, hiddenPanels]);

  const preferredIdx = responses.findIndex(
    (r) => r.modelIndex === preferredIndex
  );

  // Track whether selection mode was ever entered — once it has been,
  // we stay in the selection layout (even after deselect) to avoid a
  // jarring DOM swap between the two layout strategies.
  const [hasEnteredSelection, setHasEnteredSelection] = useState(
    () => preferredIndex !== null
  );

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- clears the carousel's active selection when a new answer starts outside replay
  useEffect(() => {
    if (isGenerating && replayIndex === undefined) {
      setPreferredIndex(null);
      setHasEnteredSelection(false);
      setSelectionExiting(false);
    }
  }, [isGenerating, replayIndex]);

  const isActivelySelected =
    !readOnly &&
    preferredIndex !== null &&
    preferredIdx !== -1 &&
    !isGenerating &&
    visibleResponses.length > 1;

  if (isActivelySelected && !hasEnteredSelection) {
    setHasEnteredSelection(true);
  }

  // Use the selection layout once a preferred response has been chosen, even
  // after deselect. Only fall through to generation layout before the first
  // selection or during active streaming. The read-only (shared) view stays in
  // generation layout so every response is shown equal-width. The narrow
  // carousel outranks it: at carousel widths a preference only moves the chip.
  const showSelectionMode =
    !readOnly &&
    !showNarrowCarousel &&
    (isActivelySelected || hasEnteredSelection);

  const layoutKind = showSelectionMode
    ? "selection"
    : showNarrowCarousel
      ? "carousel"
      : "row";
  const layoutKindRef = useRef(layoutKind);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- runs a Web Animations fade on the root DOM node when the layout kind changes
  useEffect(() => {
    if (layoutKindRef.current === layoutKind) return;
    layoutKindRef.current = layoutKind;
    if (readOnly || !rootEl || prefersReducedMotion()) return;
    const anim = rootEl.animate([{ opacity: 0.5 }, { opacity: 1 }], {
      duration: 150,
      easing: "ease-out",
    });
    return () => anim.cancel();
  }, [layoutKind, rootEl, readOnly]);

  // Trigger the slide-out animation one frame after a preferred panel is selected.
  // Uses isActivelySelected (not showSelectionMode) so re-selecting after a
  // deselect still triggers the animation.
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- waits one animation frame so the slide-out transition starts from the mounted layout
  useEffect(() => {
    if (!isActivelySelected) {
      // Don't reset selectionEntered here — handleDeselectPreferred manages it
      return;
    }
    const raf = requestAnimationFrame(() => setSelectionEntered(true));
    return () => cancelAnimationFrame(raf);
  }, [isActivelySelected]);

  // Carousel starts on the preferred card when a preference exists, else the
  // first model (the right-most side-by-side panel).
  const lastCarouselPos = Math.max(0, responses.length - 1);
  const preferredCarouselPos = responses.findIndex(
    (r) => r.modelIndex === preferredIndex
  );
  const [carouselPos, setCarouselPos] = useState(
    preferredCarouselPos !== -1 ? preferredCarouselPos : lastCarouselPos
  );
  // The track transform animates only for arrow navigation. Entry snaps and
  // resizes reposition instantly so crossing the break never plays a slide.
  const [carouselSliding, setCarouselSliding] = useState(false);
  const navToCarouselPos = useCallback((pos: number) => {
    setCarouselSliding(!prefersReducedMotion());
    setCarouselPos(pos);
  }, []);
  // Breaking into the carousel keeps continuity with the wide layout: land on
  // the preferred card when one exists, else keep the last carousel position.
  const [wasNarrow, setWasNarrow] = useState(showNarrowCarousel);
  if (wasNarrow !== showNarrowCarousel) {
    setWasNarrow(showNarrowCarousel);
    if (showNarrowCarousel && preferredCarouselPos !== -1) {
      setCarouselPos(preferredCarouselPos);
    }
  }
  const clampedCarouselPos = Math.min(carouselPos, lastCarouselPos);
  const currentCarouselResponse = responses[clampedCarouselPos];

  // Feed the send path's response-in-view rule from the carousel position.
  // A hidden card in view never becomes the implicit pick.
  const currentCarouselMessageId =
    currentCarouselResponse &&
    !hiddenPanels.has(currentCarouselResponse.modelIndex)
      ? (currentCarouselResponse.messageId ?? null)
      : null;
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- publishes the visible carousel response to the chat session store until unmount
  useEffect(() => {
    if (readOnly || parentNodeId == null || !showNarrowCarousel) return;
    if (currentCarouselMessageId != null) {
      setMostVisibleResponseId(parentNodeId, currentCarouselMessageId);
    }
    return () => setMostVisibleResponseId(parentNodeId, null);
  }, [readOnly, parentNodeId, showNarrowCarousel, currentCarouselMessageId]);

  const buildPanelProps = useCallback(
    (response: MultiModelResponse, isNonPreferred: boolean) => ({
      provider: response.provider,
      modelName: response.modelName,
      displayName: response.displayName,
      isPreferred: preferredIndex === response.modelIndex,
      isHidden: hiddenPanels.has(response.modelIndex),
      isNonPreferredInSelection: isNonPreferred,
      readOnly,
      onSelect: () => handleSelectPreferred(response.modelIndex),
      onDeselect: handleDeselectPreferred,
      onToggleVisibility: () => toggleVisibility(response.modelIndex),
      replayRun: replay?.nodeId === response.nodeId ? replay.run : undefined,
      agentMessageProps: {
        rawPackets: response.packets,
        packetCount: response.packetCount,
        timeSent: hideFooter ? undefined : response.timeSent,
        chatState:
          replay?.nodeId === response.nodeId
            ? { ...chatState, isReplay: true }
            : chatState,
        nodeId: response.nodeId,
        messageId: response.messageId,
        currentFeedback: response.currentFeedback,
        llmManager,
        otherMessagesCanSwitchTo,
        onMessageSelection,
        parentMessage,
        hideFooter,
        alwaysShowFooter,
      },
      errorMessage: response.errorMessage,
      errorCode: response.errorCode,
      isRetryable: response.isRetryable,
      errorStackTrace: response.errorStackTrace,
      errorDetails: response.errorDetails,
      isGenerating,
      selectionDisabled,
    }),
    [
      preferredIndex,
      hiddenPanels,
      readOnly,
      selectionDisabled,
      handleSelectPreferred,
      handleDeselectPreferred,
      toggleVisibility,
      chatState,
      replay,
      llmManager,
      otherMessagesCanSwitchTo,
      onMessageSelection,
      parentMessage,
      hideFooter,
      alwaysShowFooter,
      isGenerating,
    ]
  );

  if (showSelectionMode) {
    // ── Selection Layout (transform-based carousel) ──
    //
    // All panels (including hidden) sit in the track at their original A/B/C positions.
    // Hidden panels use HIDDEN_PANEL_W; non-preferred use SELECTION_PANEL_W;
    // preferred uses dynamicPrefW (up to GEN_PANEL_W_2).
    const n = responses.length;

    const dynamicPrefW =
      containerW > 0
        ? Math.min(containerW - 2 * (PEEK_W + PANEL_GAP), GEN_PANEL_W_2)
        : GEN_PANEL_W_2;

    // Uniform width shrinks with the container so the deselected track never
    // overflows and clips headers at mid widths.
    const uniformPanelW = Math.max(
      MIN_PANEL_W,
      Math.min(
        SELECTION_PANEL_W,
        containerW > 0
          ? (containerW -
              hiddenPanels.size * HIDDEN_PANEL_W -
              (n - 1) * PANEL_GAP) /
              (visibleResponses.length || 1)
          : SELECTION_PANEL_W
      )
    );

    const selectionWidths = responses.map((r, i) => {
      if (hiddenPanels.has(r.modelIndex)) return HIDDEN_PANEL_W;
      if (i === preferredIdx) return dynamicPrefW;
      return uniformPanelW;
    });

    const panelLeftEdges = selectionWidths.reduce<number[]>((acc, w, i) => {
      acc.push(i === 0 ? 0 : acc[i - 1]! + selectionWidths[i - 1]! + PANEL_GAP);
      return acc;
    }, []);

    const preferredCenterInTrack =
      panelLeftEdges[preferredIdx]! + selectionWidths[preferredIdx]! / 2;

    const uniformTrackW =
      responses.reduce(
        (sum, r) =>
          sum +
          (hiddenPanels.has(r.modelIndex) ? HIDDEN_PANEL_W : uniformPanelW),
        0
      ) +
      (n - 1) * PANEL_GAP;

    const trackTransform = selectionEntered
      ? `translateX(${containerW / 2 - preferredCenterInTrack}px)`
      : `translateX(${(containerW - uniformTrackW) / 2}px)`;

    return (
      <div
        ref={trackContainerRef}
        className="w-full overflow-x-clip"
        style={
          isActivelySelected
            ? {
                maskImage: `linear-gradient(to right, transparent 0px, black ${PEEK_W}px, black calc(100% - ${PEEK_W}px), transparent 100%)`,
                WebkitMaskImage: `linear-gradient(to right, transparent 0px, black ${PEEK_W}px, black calc(100% - ${PEEK_W}px), transparent 100%)`,
              }
            : undefined
        }
      >
        <div
          className="flex items-start"
          style={{
            gap: `${PANEL_GAP}px`,
            transition:
              (selectionEntered || selectionExiting) && !prefersReducedMotion()
                ? "transform 0.45s cubic-bezier(0.2, 0, 0, 1)"
                : "none",
            transform: trackTransform,
          }}
        >
          {responses.map((r, i) => {
            const isHidden = hiddenPanels.has(r.modelIndex);
            const isPref = r.modelIndex === preferredIndex;
            const isNonPref = !isHidden && !isPref && preferredIndex !== null;
            const finalW = selectionWidths[i]!;
            const startW = isHidden ? HIDDEN_PANEL_W : uniformPanelW;
            const capped = isNonPref && preferredPanelHeight != null;
            const overflows = capped && overflowingPanels.has(r.modelIndex);
            return (
              <div
                key={r.modelIndex}
                ref={(el) => {
                  setPanelEl(r.modelIndex, el);
                  if (isPref) setPreferredPanelEl(el);
                }}
                style={{
                  width: `${selectionEntered ? finalW : startW}px`,
                  flexShrink: 0,
                  transition:
                    (selectionEntered || selectionExiting) &&
                    !prefersReducedMotion()
                      ? "width 0.45s cubic-bezier(0.2, 0, 0, 1)"
                      : "none",
                  maxHeight: capped ? preferredPanelHeight : undefined,
                  overflow: "clip",
                  maskImage: overflows ? PANEL_FADE_MASK : undefined,
                  WebkitMaskImage: overflows ? PANEL_FADE_MASK : undefined,
                }}
              >
                <div
                  style={{ width: `${finalW}px` }}
                  className={cn(isNonPref && "opacity-50")}
                >
                  <MultiModelPanel {...buildPanelProps(r, isNonPref)} />
                </div>
              </div>
            );
          })}
        </div>
      </div>
    );
  }

  if (showNarrowCarousel) {
    const prevResponse =
      clampedCarouselPos > 0 ? responses[clampedCarouselPos - 1] : undefined;
    const nextResponse =
      clampedCarouselPos < lastCarouselPos
        ? responses[clampedCarouselPos + 1]
        : undefined;
    const prevNav = prevResponse
      ? {
          provider: prevResponse.provider,
          modelName: prevResponse.modelName,
          displayName: prevResponse.displayName,
          onClick: () => navToCarouselPos(clampedCarouselPos - 1),
        }
      : undefined;
    const nextNav = nextResponse
      ? {
          provider: nextResponse.provider,
          modelName: nextResponse.modelName,
          displayName: nextResponse.displayName,
          onClick: () => navToCarouselPos(clampedCarouselPos + 1),
        }
      : undefined;
    return (
      <div ref={setRootEl} className="w-full overflow-x-clip">
        <div
          className="flex items-start"
          style={{
            gap: `${NARROW_CAROUSEL_GAP}px`,
            transform: `translateX(-${
              clampedCarouselPos * (containerW + NARROW_CAROUSEL_GAP)
            }px)`,
            transition: carouselSliding
              ? "transform 0.45s cubic-bezier(0.2, 0, 0, 1)"
              : "none",
          }}
          onTransitionEnd={(e) => {
            if (e.target === e.currentTarget && e.propertyName === "transform")
              setCarouselSliding(false);
          }}
        >
          {responses.map((r, i) => {
            const isCurrent = i === clampedCarouselPos;
            return (
              <div
                key={r.modelIndex}
                ref={(el) => setPanelEl(r.modelIndex, el)}
                style={{ width: `${containerW}px`, flexShrink: 0 }}
              >
                <div className={cn("mx-auto", CHAT_COLUMN_WIDTH)}>
                  <MultiModelPanel
                    {...buildPanelProps(r, false)}
                    carouselPrev={isCurrent ? prevNav : undefined}
                    carouselNext={isCurrent ? nextNav : undefined}
                  />
                </div>
              </div>
            );
          })}
        </div>
      </div>
    );
  }

  const panelWidth =
    visibleResponses.length <= 2 ? GEN_PANEL_W_2 : GEN_PANEL_W_3;

  return (
    <div
      ref={setRootEl}
      // The interactive row renders only when everything fits (the carousel
      // absorbs overflow). The shared view has no carousel and scrolls.
      className={cn(readOnly ? "overflow-x-auto" : "overflow-x-clip")}
    >
      {/* raw-ok: equal-width panel row whose children carry px min/max widths, outside Section's rem spacing steps */}
      {/* Safe centering start-aligns on overflow so the scroll fallback can reach the leading hidden strip */}
      <div className="flex gap-6 items-start justify-center-safe w-full">
        {responses.map((r) => {
          const isHidden = hiddenPanels.has(r.modelIndex);
          return (
            <div
              key={r.modelIndex}
              ref={(el) => setPanelEl(r.modelIndex, el)}
              style={
                isHidden
                  ? {
                      width: HIDDEN_PANEL_W,
                      minWidth: HIDDEN_PANEL_W,
                      maxWidth: HIDDEN_PANEL_W,
                      flexShrink: 0,
                      overflow: "hidden" as const,
                    }
                  : {
                      flex: "1 1 0",
                      minWidth: MIN_PANEL_W,
                      maxWidth: panelWidth,
                    }
              }
            >
              <MultiModelPanel {...buildPanelProps(r, false)} />
            </div>
          );
        })}
      </div>
    </div>
  );
}
