"use client";

import React, {
  ForwardedRef,
  useCallback,
  useImperativeHandle,
  useLayoutEffect,
  useRef,
} from "react";
import { ScrollContainerProvider } from "@/lib/chatScroll/components/ScrollContainerContext";
import { cn } from "@opal/utils";
import {
  CHAT_GUTTER,
  CHAT_SCROLLBAR_LEFT_VAR,
  CHAT_SCROLLBAR_RIGHT_VAR,
} from "@/lib/chat/layout";
import { createScrollController } from "@/lib/chatScroll/scrollController";

const TOP_FADE_HEIGHT = "1rem";
const BOTTOM_FADE_HEIGHT = "1rem";

export interface ChatScrollContainerHandle {
  scrollToBottom: (behavior?: ScrollBehavior) => void;
  /**
   * Glide to a new turn: to the end, or, when the turn is taller than the
   * view, to its user message (the anchor) so it is not passed.
   */
  scrollToNewTurn: () => void;
}

export interface ChatScrollContainerProps {
  children: React.ReactNode;

  /**
   * CSS selector for the anchor element (e.g., "#message-123")
   * Used to scroll to a specific message position
   */
  anchorSelector?: string;

  /** Enable auto-scroll behavior (follow new content) */
  autoScroll?: boolean;

  /** Pause following for a moment (the typewriter's post-finish drain)
   *  without turning it off: a view at the bottom stays there, and
   *  catches up when the pause ends. */
  pauseFollowing?: boolean;

  /** Keep following a streaming reply when a card opens. */
  isStreaming?: boolean;

  /** Callback when scroll button visibility should change */
  onScrollButtonVisibilityChange?: (visible: boolean) => void;

  /** Session ID - resets scroll state when changed */
  sessionId?: string;

  /** Hide the scrollbar (scroll still works, just invisible) */
  hideScrollbar?: boolean;

  /** Wide width: drops the reserved scrollbar gutter so the wide column gets
   *  the room. */
  wide?: boolean;

  /** Rendered inside the scroll element, after the content: a sticky
   *  composer, or room for one laid over the view. It is not content: "at
   *  the bottom" ignores it. */
  footer?: React.ReactNode;

  /** Rendered over the view, outside the scroll element: it never scrolls
   *  and has the scroll container's context. */
  overlay?: React.ReactNode;

  /** Fade content opacity at the top and bottom edges. */
  fadeEdges?: boolean;

  /** Replace the default classes of the outer wrapper, the scroll element
   *  and the content wrapper, for a view outside the chat page. */
  className?: string;
  scrollClassName?: string;
  contentClassName?: string;

  "data-testid"?: string;
}

/** The bottom fade ends at the composer's top, not the view's bottom: the
 *  composer is laid over the view, and its model row has no fill, so content
 *  that faded only behind the composer showed through that row. */
function buildContentMask(): string {
  const composerTop = "calc(100% - var(--app-composer-height, 0px))";
  return `linear-gradient(to bottom, transparent 0%, transparent 0rem, black ${TOP_FADE_HEIGHT}, black calc(100% - var(--app-composer-height, 0px) - ${BOTTOM_FADE_HEIGHT}), transparent ${composerTop}, transparent 100%)`;
}

/** The mask is on the scroll element, so it would fade the scrollbar too.
 *  A solid strip at each side edge keeps it clear; the strips lie in the
 *  view's gutters (the scrollbar is at the left in a right-to-left layout). */
const SCROLLBAR_STRIP = "var(--chat-scrollbar-strip)";
// Narrower below `sm`, where the view's gutter is 0.5rem and a message
// bubble reaches further out: a wider strip would leave its edge unfaded.
const SCROLLBAR_STRIP_CLASS =
  "[--chat-scrollbar-strip:0.5rem] sm:[--chat-scrollbar-strip:1rem]";

function buildContentMaskStyle(): React.CSSProperties {
  const solid = "linear-gradient(black, black)";
  const image = `${buildContentMask()}, ${solid}, ${solid}`;
  const size = `100% 100%, ${SCROLLBAR_STRIP} 100%, ${SCROLLBAR_STRIP} 100%`;
  const position = "0 0, 0 0, 100% 0";
  return {
    maskImage: image,
    maskSize: size,
    maskPosition: position,
    maskRepeat: "no-repeat",
    WebkitMaskImage: image,
    WebkitMaskSize: size,
    WebkitMaskPosition: position,
    WebkitMaskRepeat: "no-repeat",
  };
}

const ChatScrollContainer = React.memo(
  React.forwardRef(function ChatScrollContainer(
    {
      children,
      anchorSelector,
      autoScroll = true,
      pauseFollowing = false,
      isStreaming = false,
      onScrollButtonVisibilityChange,
      sessionId,
      hideScrollbar = false,
      wide = false,
      footer,
      overlay,
      fadeEdges = true,
      className,
      scrollClassName,
      contentClassName,
      "data-testid": testId = "chat-scroll-container",
    }: ChatScrollContainerProps,
    ref: ForwardedRef<ChatScrollContainerHandle>
  ) {
    const scrollContainerRef = useRef<HTMLDivElement>(null);
    const contentWrapperRef = useRef<HTMLDivElement>(null);
    const controller = useRef<ReturnType<typeof createScrollController> | null>(
      null
    );

    useLayoutEffect(() => {
      const view = scrollContainerRef.current;
      const content = contentWrapperRef.current;
      if (!view || !content) return;
      const instance = createScrollController(view, content, sessionId);
      controller.current = instance;
      return () => {
        controller.current = null;
        instance.dispose();
      };
    }, [sessionId]);

    // The gutter the view reserves for its scrollbar differs by platform,
    // and CSS cannot read it; the content's side padding subtracts it.
    useLayoutEffect(() => {
      const view = scrollContainerRef.current;
      if (!view) return;
      const measure = () => {
        const left = view.clientLeft;
        const right = Math.max(0, view.offsetWidth - view.clientWidth - left);
        view.style.setProperty(CHAT_SCROLLBAR_LEFT_VAR, `${left}px`);
        view.style.setProperty(CHAT_SCROLLBAR_RIGHT_VAR, `${right}px`);
      };
      measure();
      const observer = new ResizeObserver(measure);
      observer.observe(view);
      return () => observer.disconnect();
    }, []);

    useLayoutEffect(() => {
      controller.current?.update({
        anchorSelector,
        autoScroll,
        pauseFollowing,
        isStreaming,
        onScrollButtonVisibilityChange,
      });
    }, [
      sessionId,
      anchorSelector,
      autoScroll,
      pauseFollowing,
      isStreaming,
      onScrollButtonVisibilityChange,
    ]);

    useImperativeHandle(
      ref,
      () => ({
        scrollToBottom: (behavior) =>
          controller.current?.scrollToBottom(behavior),
        scrollToNewTurn: () => controller.current?.scrollToNewTurn(),
      }),
      []
    );
    const prepareReveal = useCallback(
      (row: Element) => controller.current?.prepareReveal(row),
      []
    );
    const releaseFollowing = useCallback(
      () => controller.current?.releaseFollowing(),
      []
    );

    const observeRowHeight = useCallback(
      (row: HTMLElement, save: (height: number) => void) =>
        controller.current?.observeRowHeight(row, save),
      []
    );

    const contentMaskStyle = buildContentMaskStyle();

    return (
      <div
        className={
          className ??
          "flex flex-col flex-1 min-h-0 w-full relative overflow-hidden"
        }
      >
        <ScrollContainerProvider
          scrollContainerRef={scrollContainerRef}
          contentWrapperRef={contentWrapperRef}
          sessionId={sessionId}
          prepareReveal={prepareReveal}
          releaseFollowing={releaseFollowing}
          observeRowHeight={observeRowHeight}
        >
          <div
            key={sessionId}
            ref={scrollContainerRef}
            data-testid={testId}
            data-chat-scroll
            className={
              scrollClassName ??
              cn(
                // A size container: the latest turn's min-height is in cqh.
                // Focus and scrollIntoView keep clear of a composer laid
                // over the view.
                "flex flex-col flex-1 min-h-0 overflow-y-auto overflow-x-hidden [container-type:size] scroll-pb-(--app-composer-height)",
                hideScrollbar ? "no-scrollbar" : "default-scrollbar",
                fadeEdges && SCROLLBAR_STRIP_CLASS,
                // The wide width (and every width below md) drops the
                // reserved gutters so content gets the room; the reading
                // width keeps both-edges to avoid shift.
                !wide && "md:[scrollbar-gutter:stable_both-edges]"
              )
            }
            style={fadeEdges ? contentMaskStyle : undefined}
          >
            <div
              ref={contentWrapperRef}
              className={
                contentClassName ??
                cn("w-full flex-1 flex flex-col items-center", CHAT_GUTTER)
              }
            >
              {children}
            </div>
            {footer}
          </div>
          {overlay}
        </ScrollContainerProvider>
      </div>
    );
  })
);

ChatScrollContainer.displayName = "ChatScrollContainer";

export default ChatScrollContainer;
