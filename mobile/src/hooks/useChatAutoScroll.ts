import { RefObject, useCallback, useEffect, useRef, useState } from "react";
import {
  LayoutChangeEvent,
  NativeScrollEvent,
  NativeSyntheticEvent,
} from "react-native";

import { isWithinBottomBand } from "@/chat/autoScroll";
import { useReducedMotion } from "@/hooks/useReducedMotion";

interface ScrollableRef {
  scrollToEnd: (params?: { animated?: boolean }) => void;
}

export const ANCHOR_ONLY_MVCP = {} as const;

const AUTO_SCROLL_SETTLE_MS = 600;

export interface UseChatAutoScrollParams {
  enabled: boolean;
  contentSignature: string;
}

export interface ChatAutoScroll {
  onLoad: () => void;
  onLayout: (event: LayoutChangeEvent) => void;
  onScroll: (event: NativeSyntheticEvent<NativeScrollEvent>) => void;
  onScrollBeginDrag: () => void;
  onContentSizeChange: (width: number, height: number) => void;
  scrollToBottom: () => void;
  showScrollButton: boolean;
  maintainVisibleContentPosition: typeof ANCHOR_ONLY_MVCP;
}

export function useChatAutoScroll(
  listRef: RefObject<ScrollableRef | null>,
  { enabled, contentSignature }: UseChatAutoScrollParams,
): ChatAutoScroll {
  const didInitialScroll = useRef(false);
  // pinnedRef = "follow the bottom". A ref (not state): nothing rendered depends on it, so flipping
  // it must not re-render; it's read fresh in onScroll and at the follow rAF's fire time.
  const pinnedRef = useRef(true);
  const viewportRef = useRef(0);
  const contentHeightRef = useRef(0);
  const lastOffsetRef = useRef(0);
  const isAutoScrollingRef = useRef(false);
  const settleTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const prevSignatureRef = useRef(contentSignature);
  const prevEnabledRef = useRef(enabled);
  const rafRef = useRef<number | null>(null);
  const [showScrollButton, setShowScrollButton] = useState(false);
  const reduceMotion = useReducedMotion();

  const onLoad = useCallback(() => {
    if (didInitialScroll.current) return;
    didInitialScroll.current = true;
    listRef.current?.scrollToEnd({ animated: false });
  }, [listRef]);

  const onScroll = useCallback(
    (event: NativeSyntheticEvent<NativeScrollEvent>) => {
      const { contentOffset, contentSize, layoutMeasurement } =
        event.nativeEvent;
      const metrics = {
        offsetY: contentOffset.y,
        contentHeight: contentSize.height,
        viewportHeight: layoutMeasurement.height,
      };
      const atBottom = isWithinBottomBand(metrics);

      if (isAutoScrollingRef.current) {
        if (atBottom) isAutoScrollingRef.current = false;
        return;
      }

      viewportRef.current = metrics.viewportHeight;
      lastOffsetRef.current = metrics.offsetY;
      pinnedRef.current = atBottom;
      setShowScrollButton(!atBottom);
    },
    [],
  );

  const refreshIdleButton = useCallback(() => {
    if (
      !didInitialScroll.current ||
      viewportRef.current <= 0 ||
      contentHeightRef.current <= 0
    ) {
      return;
    }
    if (enabled && pinnedRef.current) return;
    const atBottom = isWithinBottomBand({
      offsetY: lastOffsetRef.current,
      contentHeight: contentHeightRef.current,
      viewportHeight: viewportRef.current,
    });
    setShowScrollButton(!atBottom);
  }, [enabled]);

  const onLayout = useCallback(
    (event: LayoutChangeEvent) => {
      viewportRef.current = event.nativeEvent.layout.height;
      refreshIdleButton();
    },
    [refreshIdleButton],
  );

  const onContentSizeChange = useCallback(
    (_width: number, height: number) => {
      contentHeightRef.current = height;
      refreshIdleButton();
    },
    [refreshIdleButton],
  );

  const onScrollBeginDrag = useCallback(() => {
    isAutoScrollingRef.current = false;
  }, []);

  const scrollToBottom = useCallback(() => {
    pinnedRef.current = true;
    setShowScrollButton(false);
    isAutoScrollingRef.current = true;
    listRef.current?.scrollToEnd({ animated: !reduceMotion });
    if (settleTimerRef.current) clearTimeout(settleTimerRef.current);
    settleTimerRef.current = setTimeout(() => {
      isAutoScrollingRef.current = false;
      settleTimerRef.current = null;
    }, AUTO_SCROLL_SETTLE_MS);
  }, [listRef, reduceMotion]);

  useEffect(() => {
    const contentChanged = prevSignatureRef.current !== contentSignature;
    prevSignatureRef.current = contentSignature;
    if (!contentChanged) return;
    if (!(enabled && pinnedRef.current)) return;

    if (rafRef.current != null) cancelAnimationFrame(rafRef.current);
    rafRef.current = requestAnimationFrame(() => {
      rafRef.current = null;
      if (!pinnedRef.current) return;
      listRef.current?.scrollToEnd({ animated: false });
    });
    return () => {
      if (rafRef.current != null) {
        cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
    };
  }, [contentSignature, enabled, listRef]);

  useEffect(() => {
    const reEnabled = !prevEnabledRef.current && enabled;
    prevEnabledRef.current = enabled;
    if (reEnabled && pinnedRef.current) scrollToBottom();
  }, [enabled, scrollToBottom]);

  useEffect(
    () => () => {
      if (settleTimerRef.current) clearTimeout(settleTimerRef.current);
      if (rafRef.current != null) cancelAnimationFrame(rafRef.current);
    },
    [],
  );

  return {
    onLoad,
    onLayout,
    onScroll,
    onScrollBeginDrag,
    onContentSizeChange,
    scrollToBottom,
    showScrollButton,
    maintainVisibleContentPosition: ANCHOR_ONLY_MVCP,
  };
}
