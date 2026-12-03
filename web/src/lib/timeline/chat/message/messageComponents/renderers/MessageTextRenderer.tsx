import React, { useEffect, useMemo, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import type { Components } from "react-markdown";

import { useTypewriter } from "@/hooks/useTypewriter";
import { Text } from "@opal/components";
import {
  ChatPacket,
  PacketType,
  StopReason,
} from "@/app/app/services/streamingModels";
import {
  MessageRenderer,
  FullChatState,
} from "@/lib/timeline/chat/message/messageComponents/types";
import { isFinalAnswerComplete } from "@/app/app/services/packetUtils";
import {
  stripPartialCitations,
  ScrollableTable,
  MarkdownImage,
  MarkdownLinkContent,
} from "@/lib/timeline/chat/message/messageComponents/markdownUtils";
import { BlinkingBar } from "../../BlinkingBar";
import { useVoiceMode } from "@/providers/VoiceModeProvider";
import { MemoizedAnchor } from "@/lib/timeline/chat/message/MemoizedTextComponents";
import {
  createCitationResolver,
  tableToCopyContent,
} from "@/lib/timeline/chat/message/tableCopyUtils";
import { InMessageImage } from "@/app/app/components/files/images/InMessageImage";
import { extractChatImageFileId } from "@/app/app/components/files/images/utils";
import { useInResponse } from "@/lib/timeline/components/Response";
import { ResponseCursorAnchor } from "@/lib/timeline/components/ResponseCursor";
import { AnswerMarkdown } from "@/lib/answerText/components";
import { prefersReducedMotion } from "@opal/utils";
import { useTimeout } from "@opal/hooks";
import { useSmoothStreaming } from "@/hooks/useSmoothStreaming";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import { chatFindTextKey } from "@/lib/chatFind/match";

/** Maps a visible-char count to a markdown index (skips formatting chars,
 *  extends to word boundary). Used by the voice-sync reveal path only. */
function getRevealPosition(markdown: string, cleanChars: number): number {
  const skipChars = new Set(["*", "`", "#"]);
  let cleanIndex = 0;
  let mdIndex = 0;

  while (cleanIndex < cleanChars && mdIndex < markdown.length) {
    const char = markdown[mdIndex];

    if (char !== undefined && skipChars.has(char)) {
      mdIndex++;
      continue;
    }

    if (
      char === "]" &&
      mdIndex + 1 < markdown.length &&
      markdown[mdIndex + 1] === "("
    ) {
      const closeIdx = markdown.indexOf(")", mdIndex + 2);
      if (closeIdx > 0) {
        mdIndex = closeIdx + 1;
        continue;
      }
    }

    cleanIndex++;
    mdIndex++;
  }

  while (
    mdIndex < markdown.length &&
    markdown[mdIndex] !== " " &&
    markdown[mdIndex] !== "\n"
  ) {
    mdIndex++;
  }

  return mdIndex;
}

export const MessageTextRenderer: MessageRenderer<
  ChatPacket,
  FullChatState
> = ({
  packets,
  state,
  messageNodeId,
  hasTimelineThinking,
  onComplete,
  renderType,
  animate,
  restoredTextLength = 0,
  stopPacketSeen,
  stopReason,
  children,
}) => {
  const t = useTranslations("chat.messages");
  const { enabled: smoothStreamingEnabled } = useSmoothStreaming();
  const setIsStreamDraining = useChatSessionStore(
    (state) => state.setIsStreamDraining
  );

  const lastStableSyncedContentRef = useRef("");
  const lastVisibleContentRef = useRef("");

  // Timeout guard: if TTS doesn't start within 5s of voice sync
  // activating, fall back to normal streaming. Prevents permanent
  // content suppression when the voice WebSocket fails to connect.
  const [voiceSyncTimedOut, setVoiceSyncTimedOut] = useState(false);

  const {
    revealedCharCount,
    autoPlayback,
    isAudioSyncActive,
    activeMessageNodeId,
    isAwaitingAutoPlaybackStart,
  } = useVoiceMode();

  const fullContent = packets
    .map((packet) => {
      if (
        packet.obj.type === PacketType.MESSAGE_DELTA ||
        packet.obj.type === PacketType.MESSAGE_START
      ) {
        return packet.obj.content;
      }
      return "";
    })
    .join("");

  const shouldUseAutoPlaybackSync =
    autoPlayback &&
    !voiceSyncTimedOut &&
    typeof messageNodeId === "number" &&
    activeMessageNodeId === messageNodeId;

  // The timer restarts when audio sync starts or stops.
  useTimeout(
    () => setVoiceSyncTimedOut(true),
    shouldUseAutoPlaybackSync && isAwaitingAutoPlaybackStart ? 5000 : null,
    String(isAudioSyncActive)
  );
  // Turning auto playback off clears an earlier timeout.
  if (voiceSyncTimedOut && !autoPlayback) setVoiceSyncTimedOut(false);

  // Normal streaming hands full text to the typewriter. Voice-sync
  // paths pre-slice and bypass. If shouldUseAutoPlaybackSync is false
  // (including after the 5s timeout), all paths fall through to fullContent.
  const computedContent = useMemo(() => {
    if (shouldUseAutoPlaybackSync && isAwaitingAutoPlaybackStart) {
      return "";
    }

    if (shouldUseAutoPlaybackSync && isAudioSyncActive) {
      const MIN_REVEAL_CHARS = 12;
      if (revealedCharCount < MIN_REVEAL_CHARS) {
        return "";
      }
      const revealPos = getRevealPosition(fullContent, revealedCharCount);
      return fullContent.slice(0, Math.max(revealPos, 0));
    }

    if (shouldUseAutoPlaybackSync && !stopPacketSeen) {
      return lastStableSyncedContentRef.current;
    }

    return fullContent;
  }, [
    shouldUseAutoPlaybackSync,
    isAwaitingAutoPlaybackStart,
    isAudioSyncActive,
    revealedCharCount,
    fullContent,
    stopPacketSeen,
  ]);

  // Monotonic guard for voice sync + freeze on user cancel.
  const content = useMemo(() => {
    const wasUserCancelled = stopReason === StopReason.USER_CANCELLED;

    if (wasUserCancelled && animate) {
      return lastVisibleContentRef.current;
    }

    if (!shouldUseAutoPlaybackSync) {
      return computedContent;
    }

    if (computedContent.length === 0) {
      return lastStableSyncedContentRef.current;
    }

    const last = lastStableSyncedContentRef.current;
    if (computedContent.startsWith(last)) {
      return computedContent;
    }

    if (!stopPacketSeen || wasUserCancelled) {
      return last;
    }

    return computedContent;
  }, [
    computedContent,
    shouldUseAutoPlaybackSync,
    stopPacketSeen,
    stopReason,
    animate,
  ]);

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- keeps the last synced content in a ref, so render can show it while voice sync waits without a re-render per streamed packet
  useEffect(() => {
    if (stopReason === StopReason.USER_CANCELLED) {
      return;
    }
    if (!shouldUseAutoPlaybackSync) {
      lastStableSyncedContentRef.current = "";
    } else if (content.length > 0) {
      lastStableSyncedContentRef.current = content;
    }
  }, [content, shouldUseAutoPlaybackSync, stopReason]);

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- keeps the last non-empty content in a ref, so a user cancel can freeze it without a re-render per streamed packet
  useEffect(() => {
    if (content.length > 0) {
      lastVisibleContentRef.current = content;
    }
  }, [content]);

  const isStreamingAnimationEnabled =
    animate &&
    !shouldUseAutoPlaybackSync &&
    stopReason !== StopReason.USER_CANCELLED &&
    smoothStreamingEnabled &&
    !prefersReducedMotion();

  const isStreamFinished = isFinalAnswerComplete(packets);

  const { displayed: displayedContent, isDraining } = useTypewriter(
    content,
    isStreamingAnimationEnabled,
    isStreamFinished,
    restoredTextLength,
    prefersReducedMotion
  );

  // One-way signal: stream done AND typewriter caught up. Do NOT derive
  // this from "typewriter currently behind" — it oscillates mid-stream
  // between packet bursts and would thrash the plugin pipeline.
  const streamFullyDisplayed =
    isStreamFinished && displayedContent.length >= content.length;

  // Capture `animate` at mount. `animate = !stopPacketSeen`, which only
  // ever goes true→false during a renderer's lifetime, so its mount-time
  // value distinguishes "actively-streaming renderer" (animate=true) from
  // "historical mount" (animate=false) for scroll draining below.
  const wasEverAnimatingRef = useRef(animate);

  // Keep scroll-draining updates on the session that mounted this renderer.
  const sessionIdAtMountRef = useRef(
    useChatSessionStore.getState().currentSessionId
  );
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- reports to the timeline once the typewriter's animation frame loop has revealed the finished stream
  useEffect(() => {
    if (streamFullyDisplayed) onComplete();
  }, [streamFullyDisplayed, onComplete]);

  // Mirror the typewriter's drain state into the chat-session store so
  // ChatScrollContainer can pause auto-scroll while the drain runs. Only
  // the actively-animating renderer writes — historical mounts never
  // enter the drain branch in useTypewriter.
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- publishes the typewriter drain state to the chat session store for the scroll container
  useEffect(() => {
    if (!wasEverAnimatingRef.current || !sessionIdAtMountRef.current) return;
    setIsStreamDraining(sessionIdAtMountRef.current, isDraining);
  }, [isDraining, setIsStreamDraining]);

  const processedContent = useMemo(
    () => stripPartialCitations(displayedContent),
    [displayedContent]
  );

  // Components for ReactMarkdown. Their identities change only with `docs`
  // and `citations`, so memoized blocks re-render on a citation update. The
  // other `state` fields flow through a ref, so a typewriter tick does not
  // invalidate reconciliation of the markdown subtree.
  const stateRef = useRef(state);
  // oxlint-disable-next-line react-doctor/no-ref-current-in-render -- render-phase mirror keeps markdownComponents identities stable (see block comment above)
  stateRef.current = state;
  // Finished answer blocks are memoized and re-render only when these
  // components change, so new citation data must change their identity.
  const docs = state?.docs;
  const citations = state?.citations;

  const markdownComponents = useMemo<Components>(
    () => ({
      img: MarkdownImage,
      a: ({ href, children }) => {
        const s = stateRef.current;
        const imageFileId = extractChatImageFileId(
          href,
          String(children ?? "")
        );
        if (imageFileId) {
          return (
            <InMessageImage
              fileId={imageFileId}
              fileName={String(children ?? "")}
            />
          );
        }
        return (
          <MarkdownLinkContent>
            <MemoizedAnchor
              updatePresentingDocument={s?.setPresentingDocument || (() => {})}
              docs={docs || []}
              userFiles={s?.userFiles || []}
              citations={citations}
              href={href}
            >
              {children}
            </MemoizedAnchor>
          </MarkdownLinkContent>
        );
      },
      b: ({ className, children }) => (
        <span className={className}>{children}</span>
      ),
      ul: ({ className, children, ...rest }) => (
        <ul className={className} {...rest}>
          {children}
        </ul>
      ),
      ol: ({ className, children, ...rest }) => (
        <ol className={className} {...rest}>
          {children}
        </ol>
      ),
      table: ({ node, className, children, ...rest }) => (
        <ScrollableTable
          className={className}
          getCopyContent={
            node
              ? () =>
                  tableToCopyContent(
                    node,
                    createCitationResolver(docs, citations)
                  )
              : undefined
          }
          {...rest}
        >
          {children}
        </ScrollableTable>
      ),
    }),
    [docs, citations]
  );

  const shouldShowThinkingPlaceholder =
    shouldUseAutoPlaybackSync &&
    isAwaitingAutoPlaybackStart &&
    !hasTimelineThinking &&
    !stopPacketSeen;

  const shouldShowSpeechWarmupIndicator =
    shouldUseAutoPlaybackSync &&
    !isAwaitingAutoPlaybackStart &&
    content.length === 0 &&
    fullContent.length > 0 &&
    !hasTimelineThinking &&
    !stopPacketSeen;

  // A stop turns the animation off, but the typewriter still reveals the
  // text it holds; the cursor stays at its end until the text is all shown.
  const shouldShowCursor =
    displayedContent.length > 0 &&
    ((isStreamingAnimationEnabled && !streamFullyDisplayed) ||
      (!isStreamingAnimationEnabled &&
        (!stopPacketSeen || displayedContent.length < content.length)) ||
      (shouldUseAutoPlaybackSync && content.length < fullContent.length));

  // In a response, an empty answer marks the response's one cursor.
  const inResponse = useInResponse();

  return children([
    {
      icon: null,
      status: null,
      content:
        shouldShowThinkingPlaceholder || shouldShowSpeechWarmupIndicator ? (
          <div className="italic">
            <Text as="p" font="secondary-body" color="text-04">
              {t("text.thinkingPlaceholder.text")}
            </Text>
          </div>
        ) : displayedContent.length > 0 ? (
          <div
            data-chat-find-text={
              messageNodeId === undefined
                ? undefined
                : chatFindTextKey("answer", messageNodeId)
            }
          >
            <AnswerMarkdown
              content={processedContent}
              streaming={!streamFullyDisplayed}
              cursor={shouldShowCursor}
              components={markdownComponents}
            />
          </div>
        ) : inResponse ? (
          <ResponseCursorAnchor addMargin />
        ) : (
          <BlinkingBar addMargin />
        ),
    },
  ]);
};
