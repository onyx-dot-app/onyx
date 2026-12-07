"use client";

import {
  useState,
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
} from "react";
import { FullChatState } from "@/lib/timeline/chat/message/messageComponents/types";
import { Message } from "@/app/app/types";
import { LlmManager } from "@/lib/hooks";
import { RegenerationFactory } from "@/lib/timeline/chat/message/messageComponents/AgentMessage";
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
import { SWR_KEYS } from "@/lib/swr-keys";

export interface MultiModelResponseViewProps {
  responses: MultiModelResponse[];
  chatState: FullChatState;
  llmManager: LlmManager | null;
  onRegenerate?: RegenerationFactory;
  parentMessage?: Message | null;
  otherMessagesCanSwitchTo?: number[];
  onMessageSelection?: (nodeId: number) => void;
  /** Called whenever the set of hidden panel indices changes */
  onHiddenPanelsChange?: (hidden: Set<number>) => void;
  // Blocks picking while a send is in flight, so an explicit pick can't race
  // the send's preference write and strand it off the backend mainline.
  selectionDisabled?: boolean;
  /**
   * Read-only mode for the shared view: every response stays equal-width and
   * fully visible (no selection carousel), select/hide interactions are
   * disabled, and nothing persists. The preferred response is still marked.
   */
  readOnly?: boolean;
  /** Show each answer's footer at all times (the latest turn). */
  alwaysShowFooter?: boolean;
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
  chatState,
  llmManager,
  onRegenerate,
  parentMessage,
  otherMessagesCanSwitchTo,
  onMessageSelection,
  onHiddenPanelsChange,
  selectionDisabled = false,
  readOnly = false,
  alwaysShowFooter = false,
}: MultiModelResponseViewProps) {
  const preferredResponseId = parentMessage?.preferredResponseId;
  const preferredIndexFromTree =
    preferredResponseId == null
      ? null
      : (responses.find((r) => r.messageId === preferredResponseId)
          ?.modelIndex ?? null);
  const [preferredIndex, setPreferredIndex] = useState<number | null>(
    preferredIndexFromTree
  );
  const mountedRef = useRef(false);
  useEffect(() => {
    if (preferredIndexFromTree == null) return;
    setPreferredIndex(preferredIndexFromTree);
    if (!mountedRef.current) return;
    const el = panelElsRef.current.get(preferredIndexFromTree);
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
  useEffect(() => {
    mountedRef.current = true;
  }, []);
  const parentNodeId = parentMessage?.nodeId;
  const [hiddenPanels, setHiddenPanels] = useState<Set<number>>(new Set());
  const [selectionEntered, setSelectionEntered] = useState(
    () => preferredIndex !== null
  );
  const deselectTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const [selectionExiting, setSelectionExiting] = useState(false);
  const [containerW, setContainerW] = useState(0);
  const [rootEl, setRootEl] = useState<HTMLDivElement | null>(null);

  const [trackContainerW, setTrackContainerW] = useState(0);
  const trackContainerElRef = useRef<HTMLDivElement | null>(null);
  const [trackContainerEl, setTrackContainerEl] =
    useState<HTMLDivElement | null>(null);
  // Also feeds the container-width measurement: every layout branch must keep
  // containerW live, or a resize can never switch back to the carousel.
  const trackContainerRef = useCallback((el: HTMLDivElement | null) => {
    trackContainerElRef.current = el;
    setTrackContainerEl(el);
    setRootEl(el);
  }, []);

  const [preferredPanelHeight, setPreferredPanelHeight] = useState<
    number | null
  >(null);
  const [preferredPanelEl, setPreferredPanelEl] =
    useState<HTMLDivElement | null>(null);
  const panelElsRef = useRef<Map<number, HTMLDivElement>>(new Map());
  const setPanelEl = (modelIndex: number, el: HTMLDivElement | null) => {
    if (el) {
      panelElsRef.current.set(modelIndex, el);
    } else {
      panelElsRef.current.delete(modelIndex);
    }
  };

  useLayoutEffect(() => {
    if (!rootEl) return;
    const ro = new ResizeObserver(([entry]) => {
      setContainerW(entry?.contentRect.width ?? 0);
    });
    ro.observe(rootEl);
    setContainerW(rootEl.offsetWidth);
    return () => ro.disconnect();
  }, [rootEl]);

  const [overflowingPanels, setOverflowingPanels] = useState<Set<number>>(
    new Set()
  );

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

  useLayoutEffect(() => {
    if (!trackContainerEl) return;
    const ro = new ResizeObserver(([entry]) => {
      setTrackContainerW(entry?.contentRect.width ?? 0);
    });
    ro.observe(trackContainerEl);
    setTrackContainerW(trackContainerEl.offsetWidth);
    return () => ro.disconnect();
  }, [trackContainerEl]);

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

  useEffect(() => {
    return () => {
      if (deselectTimeoutRef.current !== null) {
        clearTimeout(deselectTimeoutRef.current);
        deselectTimeoutRef.current = null;
      }
    };
  }, []);

  const isGenerating = responses.some((r) => r.isGenerating);

  const visibleResponses = responses.filter(
    (r) => !hiddenPanels.has(r.modelIndex)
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

  const toggleVisibility = (modelIndex: number) => {
    setHiddenPanels((prev) => {
      const next = new Set(prev);
      if (next.has(modelIndex)) {
        next.delete(modelIndex);
      } else {
        const visibleCount = responses.length - next.size;
        if (visibleCount <= 1) return prev;
        next.add(modelIndex);
      }
      onHiddenPanelsChange?.(next);
      return next;
    });
  };

  const { mutate: mutateCache } = useSWRConfig();
  const updateSessionMessageTree = useChatSessionStore(
    (state) => state.updateSessionMessageTree
  );
  const currentSessionId = useChatSessionStore(
    (state) => state.currentSessionId
  );

  const handleSelectPreferred = (modelIndex: number) => {
    if (isGenerating || selectionDisabled) return;

    if (deselectTimeoutRef.current !== null) {
      clearTimeout(deselectTimeoutRef.current);
      deselectTimeoutRef.current = null;
      setSelectionExiting(false);
    }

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
      void setPreferredResponse(parentMessage.messageId, response.messageId)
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
  };

  const clearPreferredInTree = () => {
    if (!parentMessage || !currentSessionId) return;
    const tree = useChatSessionStore
      .getState()
      .sessions.get(currentSessionId)?.messageTree;
    const updated =
      tree && applyPreferredResponse(tree, parentMessage.nodeId, null);
    if (updated) {
      updateSessionMessageTree(currentSessionId, updated);
    }
  };

  const handleDeselectPreferred = () => {
    if (showNarrowCarousel) {
      setPreferredIndex(null);
      clearPreferredInTree();
      return;
    }

    const scrollContainer = trackContainerElRef.current?.closest(
      "[data-chat-scroll]"
    ) as HTMLElement | null;

    setSelectionExiting(true);
    setSelectionEntered(false);
    deselectTimeoutRef.current = setTimeout(() => {
      deselectTimeoutRef.current = null;
      const scrollTop = scrollContainer?.scrollTop ?? 0;
      if (scrollContainer) scrollContainer.style.overflow = "hidden";

      const animations: Animation[] = [];
      panelElsRef.current.forEach((el, modelIndex) => {
        if (modelIndex === preferredIndex) return;
        if (hiddenPanels.has(modelIndex)) return;
        const from = el.clientHeight;
        const to = el.scrollHeight;
        if (to <= from) return;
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
  };

  const [hasEnteredSelection, setHasEnteredSelection] = useState(
    () => preferredIndex !== null
  );

  useEffect(() => {
    if (isGenerating) {
      setPreferredIndex(null);
      setHasEnteredSelection(false);
      setSelectionExiting(false);
    }
  }, [isGenerating]);

  const preferredIdx = responses.findIndex(
    (r) => r.modelIndex === preferredIndex
  );

  const isActivelySelected =
    !readOnly &&
    preferredIndex !== null &&
    preferredIdx !== -1 &&
    !isGenerating &&
    visibleResponses.length > 1;

  useEffect(() => {
    if (isActivelySelected) setHasEnteredSelection(true);
  }, [isActivelySelected]);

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

  useEffect(() => {
    if (!isActivelySelected) {
      return;
    }
    const raf = requestAnimationFrame(() => setSelectionEntered(true));
    return () => cancelAnimationFrame(raf);
  }, [isActivelySelected]);

  const lastCarouselPos = Math.max(0, responses.length - 1);
  const preferredCarouselPos = responses.findIndex(
    (r) => r.modelIndex === preferredIndex
  );
  const [carouselPos, setCarouselPos] = useState(
    preferredCarouselPos !== -1 ? preferredCarouselPos : lastCarouselPos
  );
  const [carouselSliding, setCarouselSliding] = useState(false);
  const navToCarouselPos = (pos: number) => {
    setCarouselSliding(!prefersReducedMotion());
    setCarouselPos(pos);
  };
  const wasNarrowRef = useRef(showNarrowCarousel);
  useEffect(() => {
    const entered = showNarrowCarousel && !wasNarrowRef.current;
    wasNarrowRef.current = showNarrowCarousel;
    if (entered && preferredCarouselPos !== -1) {
      setCarouselPos(preferredCarouselPos);
    }
  }, [showNarrowCarousel, preferredCarouselPos]);
  const clampedCarouselPos = Math.min(carouselPos, lastCarouselPos);
  const currentCarouselResponse = responses[clampedCarouselPos];

  const currentCarouselMessageId =
    currentCarouselResponse &&
    !hiddenPanels.has(currentCarouselResponse.modelIndex)
      ? (currentCarouselResponse.messageId ?? null)
      : null;
  useEffect(() => {
    if (readOnly || parentNodeId == null || !showNarrowCarousel) return;
    if (currentCarouselMessageId != null) {
      setMostVisibleResponseId(parentNodeId, currentCarouselMessageId);
    }
    return () => setMostVisibleResponseId(parentNodeId, null);
  }, [readOnly, parentNodeId, showNarrowCarousel, currentCarouselMessageId]);

  const buildPanelProps = (
    response: MultiModelResponse,
    isNonPreferred: boolean
  ) => ({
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
    agentMessageProps: {
      rawPackets: response.packets,
      packetCount: response.packetCount,
      timeSent: response.timeSent,
      chatState,
      nodeId: response.nodeId,
      messageId: response.messageId,
      currentFeedback: response.currentFeedback,
      llmManager,
      otherMessagesCanSwitchTo,
      onMessageSelection,
      onRegenerate,
      parentMessage,
      alwaysShowFooter,
    },
    errorMessage: response.errorMessage,
    errorCode: response.errorCode,
    isRetryable: response.isRetryable,
    errorStackTrace: response.errorStackTrace,
    errorDetails: response.errorDetails,
    isGenerating,
    selectionDisabled,
  });

  if (showSelectionMode) {
    const n = responses.length;

    const dynamicPrefW =
      trackContainerW > 0
        ? Math.min(trackContainerW - 2 * (PEEK_W + PANEL_GAP), GEN_PANEL_W_2)
        : GEN_PANEL_W_2;

    const uniformPanelW = Math.max(
      MIN_PANEL_W,
      Math.min(
        SELECTION_PANEL_W,
        trackContainerW > 0
          ? (trackContainerW -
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
      ? `translateX(${trackContainerW / 2 - preferredCenterInTrack}px)`
      : `translateX(${(trackContainerW - uniformTrackW) / 2}px)`;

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
                <MultiModelPanel
                  {...buildPanelProps(r, false)}
                  carouselPrev={isCurrent ? prevNav : undefined}
                  carouselNext={isCurrent ? nextNav : undefined}
                />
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
      className={cn(readOnly ? "overflow-x-auto" : "overflow-x-clip")}
    >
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
