"use client";

import {
  getToolKey,
  parseToolKey,
} from "@/lib/timeline/chat/message/messageComponents/toolDisplayHelpers";

import React, {
  useRef,
  useMemo,
  useEffect,
  useLayoutEffect,
  useState,
} from "react";
import { cn } from "@opal/utils";
import type { CitationMap } from "@/app/app/types";
import {
  Packet,
  PacketType,
  StopReason,
  type UserMessage,
} from "@/app/app/services/streamingModels";
import CustomToolAuthCard from "@/lib/timeline/chat/message/messageComponents/CustomToolAuthCard";
import { FullChatState } from "@/lib/timeline/chat/message/messageComponents/types";
import { FeedbackType } from "@/app/app/types";
import { Section } from "@opal/layouts";
import MessageNavigation from "@/lib/timeline/chat/message/MessageNavigation";
import MessageFooter from "@/lib/timeline/chat/message/MessageFooter";
import { HumanMessageBubble } from "@/lib/timeline/chat/message/HumanMessage";
import { chatFindInlineKey } from "@/lib/chatFind/match";
import {
  toChatTimelineEntry,
  type TransformedStep,
  type TurnGroup,
} from "@/lib/timeline/chat/transformers";
import type {
  GroupedPacket,
  PlacedOutput,
  PlacedPublishedFile,
} from "@/lib/timeline/chat/hooks/packetProcessor";
import { createCitationResolver } from "@/lib/timeline/chat/message/tableCopyUtils";
import {
  answerToClipboard,
  handleCopy,
} from "@/lib/timeline/chat/message/copyingUtils";
import {
  type AuthError,
  useAuthErrors,
} from "@/lib/timeline/chat/message/messageComponents/hooks/useAuthErrors";
import { useAwaitingUser, useIsSharedChat } from "@/lib/chat/hooks";
import { readToolQuestions } from "@/lib/chat/toolQuestions";
import { useRunStepOpenState } from "@/lib/timeline/components/RunStep";
import type { ToolCallPlacement } from "@/lib/chat/toolApprovals";
import { getMessageSwitching } from "@/lib/timeline/chat/message/messageComponents/messageSwitching";
import { RendererComponent } from "@/lib/timeline/chat/message/messageComponents/renderMessageComponent";
import { GeneratedImageGrid } from "@/lib/timeline/chat/message/messageComponents/renderers/ImageToolRenderer";
import { WidgetCard } from "@/sections/chat/WidgetCard";
import { PublishedFileCards } from "@/sections/chat/PublishedFileCards";
import { usePacketProcessor } from "@/lib/timeline/chat/hooks/usePacketProcessor";
import { useRefreshHostedPages } from "@/lib/hostedPages/hooks";
import { useRefreshSavedSkills } from "@/lib/skills/hooks";
import { usePacedTurnGroups } from "@/lib/timeline/chat/hooks/usePacedTurnGroups";
import { MESSAGE_TOOLBAR_LEAD } from "@/lib/chat/layout";
import {
  ErrorCard,
  type ErrorCardProps,
} from "@/lib/timeline/chat/message/ErrorBanner";
import MessageToolbar from "@/lib/timeline/chat/message/messageComponents/MessageToolbar";
import SourcesButton from "@/lib/timeline/chat/message/messageComponents/SourcesButton";
import { LlmManager } from "@/lib/hooks";
import { Message } from "@/app/app/types";
import { Button, MessageCard, Text, Hoverable } from "@opal/components";
import { SvgClock, SvgHourglass, SvgRefreshCw } from "@opal/icons";
import { AgentTimeline } from "@/lib/timeline/chat/AgentTimeline";
import { ContextCompactedDivider } from "@/lib/timeline/components/ContextCompactedDivider";
import { responseCursorItem } from "@/lib/timeline/components/ResponseCursor";
import {
  Response,
  RESPONSE_CURSOR_KEY,
  ResponseCursorScope,
  type ResponseItem,
} from "@/lib/timeline/components/Response";
import { useVoiceMode } from "@/providers/VoiceModeProvider";
import { getTextContent } from "@/app/app/services/packetUtils";
import { removeThinkingTokens } from "@/app/app/services/thinkingTokens";
import { useTranslations } from "next-intl";
import { GALLERY_ROOT_ATTR } from "@/app/app/components/files/images/gallery";
import MentionAnswerBlock, {
  groupCitations,
} from "@/lib/timeline/chat/renderers/agent/MentionAnswerBlock";
import {
  mentionAnswerText,
  mentionedAgent,
  readMentionAnswer,
} from "@/lib/timeline/chat/renderers/agent/mentionAnswers";
import AnswerAgentLabel from "@/sections/chat/AnswerAgentLabel";

export type RegenerationFactory = (regenerationRequest: {
  messageId: number;
  parentMessage: Message;
}) => () => Promise<void>;

export interface AgentMessageProps {
  /** The wait call has ended, but its agents are still running. */
  activeWait?: Packet;
  rawPackets: Packet[];
  restoredPacketCount?: number;
  packetCount?: number; // Tracked separately for React memo comparison (avoids reading from mutated array)
  chatState: FullChatState;
  nodeId: number;
  messageId?: number;
  currentFeedback?: FeedbackType | null;
  llmManager: LlmManager | null;
  otherMessagesCanSwitchTo?: number[];
  onMessageSelection?: (nodeId: number) => void;
  onRegenerate?: RegenerationFactory;
  parentMessage?: Message | null;
  // Duration in seconds for processing this message (agent messages only)
  processingDurationSeconds?: number;
  timeSent?: string;
  /** Hide the feedback/toolbar footer (used in multi-model non-preferred panels) */
  hideFooter?: boolean;
  /** Show the footer at all times, not only on hover (the latest answer). */
  alwaysShowFooter?: boolean;
  /** The error that ended this response after some of it showed. Its card is
   *  the last item of the response, before the toolbar. */
  failure?: ErrorCardProps;
  /** Disable autoplay for non-primary or failed responses. */
  disableTTS?: boolean;
  /** The saved response says that the chat summarized its older messages
   * under it. A live response says so with its packet. */
  contextCompacted?: boolean;
}

interface ResponseSection {
  userMessage: UserMessage | null;
  turnIndex: number;
  toolGroups: TurnGroup[];
  /** Text that a later step of this section follows. */
  interimGroups: GroupedPacket[];
  displayGroups: GroupedPacket[];
  /** The answers of the agents that the question named. */
  mentionGroups: GroupedPacket[];
  outputs: PlacedOutput[];
  publishedFiles: PlacedPublishedFile[];
  authErrors: AuthError[];
}

// TODO: Consider more robust comparisons:
// - `chatState.docs`, `chatState.citations`, and `otherMessagesCanSwitchTo` use
//   reference equality. Shallow array/object comparison would be more robust if
//   these are recreated with the same values.
function arePropsEqual(
  prev: AgentMessageProps,
  next: AgentMessageProps
): boolean {
  return (
    prev.nodeId === next.nodeId &&
    prev.messageId === next.messageId &&
    prev.currentFeedback === next.currentFeedback &&
    // Compare packetCount (primitive) instead of rawPackets.length
    // The array is mutated in place, so reading .length from prev and next would return same value
    prev.packetCount === next.packetCount &&
    prev.rawPackets === next.rawPackets &&
    prev.activeWait === next.activeWait &&
    prev.restoredPacketCount === next.restoredPacketCount &&
    prev.chatState.isReplay === next.chatState.isReplay &&
    prev.chatState.agent?.id === next.chatState.agent?.id &&
    prev.chatState.docs === next.chatState.docs &&
    prev.chatState.citations === next.chatState.citations &&
    prev.chatState.overriddenModel === next.chatState.overriddenModel &&
    prev.chatState.researchType === next.chatState.researchType &&
    prev.otherMessagesCanSwitchTo === next.otherMessagesCanSwitchTo &&
    prev.onRegenerate === next.onRegenerate &&
    prev.parentMessage?.messageId === next.parentMessage?.messageId &&
    prev.llmManager?.isLoadingProviders ===
      next.llmManager?.isLoadingProviders &&
    prev.processingDurationSeconds === next.processingDurationSeconds &&
    prev.timeSent === next.timeSent &&
    prev.hideFooter === next.hideFooter &&
    prev.failure?.error === next.failure?.error &&
    prev.failure?.errorCode === next.failure?.errorCode &&
    prev.failure?.details === next.failure?.details &&
    prev.failure?.stackTrace === next.failure?.stackTrace &&
    prev.alwaysShowFooter === next.alwaysShowFooter &&
    prev.disableTTS === next.disableTTS &&
    prev.contextCompacted === next.contextCompacted
  );
}

const AgentMessage = React.memo(function AgentMessage({
  activeWait,
  rawPackets,
  packetCount,
  restoredPacketCount: replayPacketCount = 0,
  chatState,
  nodeId,
  messageId,
  currentFeedback,
  llmManager,
  otherMessagesCanSwitchTo,
  onMessageSelection,
  onRegenerate,
  parentMessage,
  processingDurationSeconds,
  timeSent,
  hideFooter,
  failure,
  alwaysShowFooter,
  disableTTS,
  contextCompacted: savedContextCompacted = false,
}: AgentMessageProps) {
  const { isReplay } = chatState;
  const [mountedPrefix, setMountedPrefix] = useState(() => ({
    nodeId,
    count: rawPackets.length,
  }));
  const mounted =
    mountedPrefix.nodeId === nodeId
      ? mountedPrefix
      : { nodeId, count: rawPackets.length };
  if (mounted !== mountedPrefix) setMountedPrefix(mounted);
  const restoredPacketCount = Math.max(replayPacketCount, mounted.count);
  const t = useTranslations("chat.messages");
  const actionsId = React.useId();

  const {
    citations,
    citationMap,
    documentMap,
    toolGroups,
    toolTurnGroups,
    codeModeWorking,
    displayGroups,
    interimDisplayGroups,
    mentionGroups,
    stopPacketSeen,
    stopReason,
    placedOutputs,
    publishedFiles,
    savedSkillIds,
    hostedPageIds,
    isComplete,
    onRenderComplete,
    finalAnswerComing,
    toolProcessingDuration,
    acceptedPacketCount,
    contextCompacted: streamedContextCompacted,
  } = usePacketProcessor(rawPackets, nodeId);
  const contextCompacted = savedContextCompacted || streamedContextCompacted;
  // A saved skill shows in the skill lists, the `@` menu and its page.
  useRefreshSavedSkills(isReplay ? [] : savedSkillIds);
  // A page that the agent hosted runs in its file tab.
  useRefreshHostedPages(isReplay ? [] : hostedPageIds);

  // Show preceding output in full before revealing an accepted user message.
  const visiblePacketCount = Math.max(restoredPacketCount, acceptedPacketCount);
  const lastVisiblePacket =
    rawPackets[Math.min(visiblePacketCount, rawPackets.length) - 1];
  // Kept until the last visible packet changes, so its identity is stable.
  const [visiblePrefix, setVisiblePrefix] = useState<{
    nodeId: number;
    lastPacket: Packet | undefined;
    groups: Map<string, number>;
  }>(() => ({
    nodeId,
    lastPacket: lastVisiblePacket,
    groups: countVisibleText(rawPackets, visiblePacketCount),
  }));
  let visibleGroups = visiblePrefix.groups;
  if (
    visiblePrefix.nodeId !== nodeId ||
    visiblePrefix.lastPacket !== lastVisiblePacket
  ) {
    visibleGroups = countVisibleText(rawPackets, visiblePacketCount);
    setVisiblePrefix({
      nodeId,
      lastPacket: lastVisiblePacket,
      groups: visibleGroups,
    });
  }

  const { pacedTurnGroups, pacedDisplayGroups, pacedFinalAnswerComing } =
    usePacedTurnGroups(
      toolTurnGroups,
      displayGroups,
      stopPacketSeen,
      nodeId,
      finalAnswerComing,
      visibleGroups
    );

  const authErrors = useAuthErrors(isReplay ? [] : rawPackets);
  const [connectedAuthErrors, setConnectedAuthErrors] = useState<
    ReadonlySet<string>
  >(() => new Set());
  const awaitingUser = useAwaitingUser(rawPackets);
  const questions = readToolQuestions(rawPackets).entries;
  const stepOpenState = useRunStepOpenState();

  const sections = useMemo(() => {
    const sections: ResponseSection[] = [
      {
        userMessage: null,
        turnIndex: -1,
        toolGroups: [],
        interimGroups: [],
        displayGroups: [],
        mentionGroups: [],
        outputs: [],
        publishedFiles: [],
        authErrors: [],
      },
    ];
    let current = sections[0]!;
    for (const group of pacedDisplayGroups) {
      const input = group.packets[0]?.obj;
      if (input?.type === PacketType.USER_MESSAGE) {
        current = {
          userMessage: input,
          turnIndex: group.turn_index,
          toolGroups: [],
          interimGroups: [],
          displayGroups: [],
          mentionGroups: [],
          outputs: [],
          publishedFiles: [],
          authErrors: [],
        };
        sections.push(current);
      } else {
        current.displayGroups.push(group);
      }
    }
    // A message that the user typed to answer questions shows as the user's
    // message after the questions' step; later output follows it. One
    // message answers every question that waits, and those were asked in
    // one turn.
    for (const { turnIndex, request, resolution } of questions) {
      const message = resolution?.message ?? null;
      if (
        message === null ||
        sections.some((section) => section.turnIndex === turnIndex)
      )
        continue;
      const position = sections.findLastIndex(
        (section) => section.turnIndex < turnIndex
      );
      const before = sections[position]!;
      sections.splice(position + 1, 0, {
        userMessage: {
          type: PacketType.USER_MESSAGE,
          id: `question:${request.question_request_id}`,
          message,
          mentions: [],
        },
        turnIndex,
        toolGroups: [],
        interimGroups: [],
        displayGroups: before.displayGroups.filter(
          (group) => group.turn_index > turnIndex
        ),
        mentionGroups: [],
        outputs: [],
        publishedFiles: [],
        authErrors: [],
      });
      before.displayGroups = before.displayGroups.filter(
        (group) => group.turn_index <= turnIndex
      );
    }
    let index = 0;
    for (const group of pacedTurnGroups) {
      // Timeline turns are renumbered; compare the packet turn of the step.
      const packetTurn = parseToolKey(group.steps[0]!.groupKey).turn_index;
      while (
        index + 1 < sections.length &&
        packetTurn > sections[index + 1]!.turnIndex
      ) {
        index++;
      }
      sections[index]!.toolGroups.push(group);
    }
    for (const group of interimDisplayGroups) {
      sections
        .findLast((section) => section.turnIndex < group.turn_index)!
        .interimGroups.push(group);
    }
    for (const group of mentionGroups) {
      sections
        .findLast((section) => section.turnIndex < group.turn_index)!
        .mentionGroups.push(group);
    }
    for (const output of placedOutputs) {
      sections
        .findLast((section) => section.turnIndex < output.turnIndex)!
        .outputs.push(output);
    }
    for (const file of publishedFiles) {
      sections
        .findLast((section) => section.turnIndex < file.turnIndex)!
        .publishedFiles.push(file);
    }
    for (const error of authErrors) {
      sections
        .findLast((section) => section.turnIndex < error.turnIndex)!
        .authErrors.push(error);
    }
    return sections;
  }, [
    pacedDisplayGroups,
    pacedTurnGroups,
    interimDisplayGroups,
    mentionGroups,
    placedOutputs,
    publishedFiles,
    authErrors,
    questions,
  ]);
  const lastAnswerGroup = sections.at(-1)!.displayGroups.at(-1);

  // Merge streaming citation/document data with chatState props.
  // NOTE: citationMap and documentMap from usePacketProcessor are mutated in
  // place (same object reference), so we use citations.length / documentMap.size
  // as change-detection proxies to bust the memo cache when new data arrives.
  const mergedCitations = useMemo(
    () => ({
      ...chatState.citations,
      ...citationMap,
    }),
    [chatState.citations, citationMap, citations.length]
  );

  // Merge streaming documentMap into chatState.docs so inline citation chips
  // can resolve [1] → document even when chatState.docs is empty (multi-model).
  const mergedDocs = useMemo(() => {
    const propDocs = chatState.docs ?? [];
    if (documentMap.size === 0) return propDocs;
    const seen = new Set(propDocs.map((d) => d.document_id));
    const extras = Array.from(documentMap.values()).filter(
      (d) => !seen.has(d.document_id)
    );
    return extras.length > 0 ? [...propDocs, ...extras] : propDocs;
  }, [chatState.docs, documentMap, documentMap.size]);

  // Create a chatState that uses streaming citations and documents for immediate rendering.
  // Memoized with granular dependencies to prevent cascading re-renders.
  // Note: chatState object is recreated upstream on every render, so we depend on
  // individual fields instead of the whole object for proper memoization.
  const effectiveChatState = useMemo<FullChatState>(
    () => ({
      ...chatState,
      citations: mergedCitations,
      docs: mergedDocs,
    }),
    [
      chatState.isReplay,
      chatState.agent,
      chatState.setPresentingDocument,
      chatState.overriddenModel,
      chatState.researchType,
      mergedCitations,
      mergedDocs,
    ]
  );

  // Only the owner switches an answer's versions.
  const shared = useIsSharedChat();
  const {
    currentMessageInd,
    includeMessageSwitcher,
    getPreviousMessage,
    getNextMessage,
  } = getMessageSwitching({
    nodeId,
    otherMessagesCanSwitchTo,
    onMessageSelection: shared ? undefined : onMessageSelection,
  });

  const {
    streamTTS,
    resetTTS,
    stopTTS,
    activeMessageNodeId,
    isTTSPlaying,
    isAwaitingAutoPlaybackStart,
  } = useVoiceMode();
  const hasActions =
    isComplete &&
    !hideFooter &&
    !(
      (isTTSPlaying || isAwaitingAutoPlaybackStart) &&
      activeMessageNodeId === nodeId
    );
  const activeTTSNodeIdRef = useRef(activeMessageNodeId);
  useEffect(() => {
    activeTTSNodeIdRef.current = activeMessageNodeId;
  }, [activeMessageNodeId]);
  const ttsCompletedRef = useRef(false);
  const hasStreamedIncompleteRef = useRef(false);
  const hasObservedPacketGrowthRef = useRef(false);
  const lastSeenPacketCountRef = useRef(packetCount ?? rawPackets.length);
  const streamTTSRef = useRef(streamTTS);

  // Keep streamTTS ref in sync without triggering effect re-runs
  useEffect(() => {
    streamTTSRef.current = streamTTS;
  }, [streamTTS]);

  // Stream TTS as text content arrives - only for messages still streaming
  // Uses ref for streamTTS to avoid re-triggering when its identity changes
  // Note: packetCount is used instead of rawPackets because the array is mutated in place
  useLayoutEffect(() => {
    if (isReplay) return;
    const effectivePacketCount = packetCount ?? rawPackets.length;
    if (effectivePacketCount > lastSeenPacketCountRef.current) {
      hasObservedPacketGrowthRef.current = true;
    }
    lastSeenPacketCountRef.current = effectivePacketCount;

    if (ttsCompletedRef.current) return;

    // A failed answer must close any autoplay session it already started.
    if (disableTTS) {
      if (hasStreamedIncompleteRef.current) {
        stopTTS();
        ttsCompletedRef.current = true;
      }
      return;
    }
    if (replayPacketCount > 0) return;

    // If user cancelled generation, do not send more text to TTS.
    if (stopPacketSeen && stopReason === StopReason.USER_CANCELLED) {
      ttsCompletedRef.current = true;
      return;
    }

    const textContent = removeThinkingTokens(getTextContent(rawPackets)).trim();
    if (!textContent) return;

    // Only autoplay messages that were observed streaming in this lifecycle.
    // Prevents historical, already-complete chats from re-triggering read-aloud on mount.
    if (!isComplete) {
      if (!hasObservedPacketGrowthRef.current) {
        return;
      }
      hasStreamedIncompleteRef.current = true;
      streamTTSRef.current(textContent, false, nodeId);
      return;
    }

    if (hasStreamedIncompleteRef.current) {
      streamTTSRef.current(textContent, true, nodeId);
      ttsCompletedRef.current = true;
    }
  }, [
    isReplay,
    disableTTS,
    stopTTS,
    packetCount,
    replayPacketCount,
    isComplete,
    rawPackets,
    nodeId,
    stopPacketSeen,
    stopReason,
  ]); // packetCount triggers on new packets since rawPackets is mutated in place

  useEffect(() => {
    if (
      !isReplay &&
      stopPacketSeen &&
      stopReason === StopReason.USER_CANCELLED
    ) {
      stopTTS({ manual: true });
    }
  }, [isReplay, stopPacketSeen, stopReason, stopTTS]);

  useEffect(() => {
    ttsCompletedRef.current = false;
    hasStreamedIncompleteRef.current = false;
    hasObservedPacketGrowthRef.current = false;
    lastSeenPacketCountRef.current = packetCount ?? rawPackets.length;
  }, [nodeId]);

  // Reset TTS when this message unmounts or its nodeId changes, if it is the
  // one speaking. A chat unmounts rows far from the viewport, and that must
  // not stop another message's audio.
  useEffect(() => {
    return () => {
      if (!isReplay && activeTTSNodeIdRef.current === nodeId) resetTTS();
    };
  }, [isReplay, nodeId, resetTTS]);

  const statusLines = (isLastSection: boolean): ResponseItem[] => {
    if (!isLastSection) return [];
    const lines: ResponseItem[] = [];
    // A stopped response says so, after any part of it that streamed.
    if (stopReason === StopReason.USER_CANCELLED) {
      lines.push({
        kind: "notice",
        key: "stopped",
        node: (
          // The line starts on the answer text rail.
          <div className="ps-3">
            <Text as="p" font="secondary-body" color="text-03">
              {t("agentMessage.stoppedGeneration.text")}
            </Text>
          </div>
        ),
      });
    }
    if (stopPacketSeen && stopReason === StopReason.TIMED_OUT) {
      lines.push({
        kind: "notice",
        key: "timed-out",
        node: (
          <MessageCard
            variant="warning"
            outerPadding={1}
            innerPadding={1}
            icon={SvgClock}
            title={t("agentMessage.timedOut.text")}
          />
        ),
      });
    }
    if (stopPacketSeen && stopReason === StopReason.APPROVAL_EXPIRED) {
      lines.push({
        kind: "notice",
        key: "approval-expired",
        node: (
          <MessageCard
            variant="warning"
            outerPadding={1}
            innerPadding={1}
            icon={SvgHourglass}
            title={t("agentMessage.approvalExpired.text")}
          />
        ),
      });
    }
    if (failure) {
      lines.push({
        kind: "notice",
        key: "failure",
        node: <ErrorCard {...failure} />,
      });
    }
    return lines;
  };

  // The server says that the chat's agent ended quietly after the named
  // agents' answers: its steps only read.
  const quietEnd = rawPackets.some(
    (packet) => packet.obj.type === PacketType.QUIET_END
  );
  // A quiet end hides the chat agent's segments after the last named answer,
  // in its section and in each section after it.
  const firstQuietSection = sections.findLastIndex(
    (section) => section.mentionGroups.length > 0
  );
  const renderedSections = useMemo(
    () =>
      sections.map((section, index) => ({
        section,
        segments: buildSectionSegments(
          section,
          toolTurnGroups,
          index < sections.length - 1 || isComplete,
          quietEnd && firstQuietSection !== -1 && index >= firstQuietSection,
          sections
            .slice(0, index)
            .some((earlier) => earlier.mentionGroups.length > 0)
        ),
      })),
    [sections, toolTurnGroups, isComplete, quietEnd, firstQuietSection]
  );
  // A quiet end hides the chat agent's last text, which then never renders
  // to report its end; the turn still ends, live and on reload.
  const lastAnswerHidden =
    lastAnswerGroup !== undefined &&
    !renderedSections.some(({ segments }) =>
      segments.some(
        (segment) =>
          segment.kind === "text" && segment.group === lastAnswerGroup
      )
    );
  useEffect(() => {
    if (stopPacketSeen && lastAnswerHidden) onRenderComplete();
  }, [stopPacketSeen, lastAnswerHidden, onRenderComplete]);
  /** The turn's answer texts in order; a named agent's answer carries its
   * own citations, which its run numbered. */
  function getAnswerParts(): { text: string; citations?: CitationMap }[] {
    return renderedSections.flatMap(({ segments }) =>
      segments.flatMap((segment) => {
        if (segment.kind === "text")
          return [
            {
              text: removeThinkingTokens(getTextContent(segment.group.packets)),
            },
          ];
        if (segment.kind !== "mention") return [];
        // Each named agent's answer under its name, as the saved message
        // holds it.
        const answer = readMentionAnswer(segment.group);
        const text = mentionAnswerText(answer);
        const name =
          mentionedAgent(answer.agentId, parentMessage?.mentions, [])?.name ||
          t("mentionAnswer.unknownAgent");
        return text
          ? [
              {
                text: `${name}:\n${text}`,
                citations: groupCitations(segment.group),
              },
            ]
          : [];
      })
    );
  }

  function getAnswerBlocks() {
    return getAnswerParts().map((part) => part.text);
  }

  // A step runs while its row still streams. Answer text that streams takes
  // the cursor back, also over a step that never got its end packet.
  // Citations arrive between the deltas of the text they cite.
  const latestType = rawPackets.findLast(
    (packet) => packet.obj.type !== PacketType.CITATION_INFO
  )?.obj.type;
  const textStreams =
    latestType === PacketType.MESSAGE_START ||
    latestType === PacketType.MESSAGE_DELTA;
  const stepRunning =
    !stopPacketSeen &&
    !textStreams &&
    (sections.at(-1)?.toolGroups ?? []).some((group) =>
      group.steps.some(
        (step) => toChatTimelineEntry(step).status === "streaming"
      )
    );

  // A response stopped before anything showed has nothing to copy, rate or
  // read aloud: its toolbar shows only the time, and the switch to other
  // versions when there are some.
  // Text between steps counts too: it renders like the answer.
  const stoppedEmpty =
    stopReason === StopReason.USER_CANCELLED &&
    sections.every(
      (section) =>
        section.displayGroups.length === 0 &&
        section.interimGroups.length === 0 &&
        section.mentionGroups.length === 0
    );
  // Named agents answered and the chat's agent wrote nothing of its own: each
  // answer has its own toolbar, and the turn's keeps only its controls.
  const rootSilent =
    sections.some((section) => section.mentionGroups.length > 0) &&
    renderedSections.every(({ segments }) =>
      segments.every(
        (segment) =>
          segment.kind === "mention" ||
          (segment.kind === "run" && segment.turnGroups.length === 0)
      )
    );
  // With a silent chat agent, Regenerate joins the last named answer's
  // toolbar, so the turn has one row of controls. Input that the user sends
  // during the turn can start a later section with no named answer.
  const lastMentionSection = renderedSections.findLastIndex(({ segments }) =>
    segments.some((segment) => segment.kind === "mention")
  );
  const canRegenerate =
    !!onRegenerate &&
    messageId !== undefined &&
    !!parentMessage &&
    parentMessage.type !== "agent_results" &&
    !shared &&
    llmManager !== null;
  // As on the turn's own toolbar: once the turn ends, where a toolbar shows.
  const turnRegenerate = rootSilent &&
    canRegenerate &&
    isComplete &&
    !hideFooter && (
      <Button
        prominence="tertiary"
        icon={SvgRefreshCw}
        size="md"
        tooltip={t("mentionAnswer.regenerateTurn")}
        aria-label={t("mentionAnswer.regenerateTurn")}
        onClick={() => onRegenerate({ messageId, parentMessage })()}
        data-testid="AgentMessage/regenerate"
      />
    );
  const showToolbar =
    hasActions &&
    (rootSilent
      ? includeMessageSwitcher
      : !stoppedEmpty || includeMessageSwitcher);

  // The toolbar band, right under the answer's items.
  // A silent chat agent's controls are in the last named answer's toolbar.
  const footer = isComplete &&
    !(rootSilent && !includeMessageSwitcher) &&
    (!hideFooter || timeSent) && (
      <MessageFooter
        data-testid="AgentMessage/footer"
        id={actionsId}
        timeSent={timeSent}
        alwaysShow={alwaysShowFooter}
        trailing={
          !hideFooter &&
          !stoppedEmpty && (
            <SourcesButton
              nodeId={nodeId}
              citations={citations}
              documentMap={documentMap}
            />
          )
        }
      >
        {showToolbar && (
          <MessageToolbar
            nodeId={nodeId}
            messageId={messageId}
            includeMessageSwitcher={includeMessageSwitcher}
            currentMessageInd={currentMessageInd}
            otherMessagesCanSwitchTo={otherMessagesCanSwitchTo}
            getPreviousMessage={getPreviousMessage}
            getNextMessage={getNextMessage}
            onMessageSelection={onMessageSelection}
            getCopyContent={() =>
              answerToClipboard(
                getAnswerBlocks(),
                createCitationResolver(mergedDocs, mergedCitations),
                getAnswerParts().map((part) =>
                  part.citations
                    ? createCitationResolver(mergedDocs, part.citations)
                    : undefined
                )
              )
            }
            getSpokenText={() => getAnswerBlocks().join("\n\n")}
            navigationOnly={stoppedEmpty || rootSilent}
            currentFeedback={currentFeedback}
            onRegenerate={onRegenerate}
            parentMessage={parentMessage}
            llmManager={llmManager}
            currentModelName={chatState.overriddenModel}
            currentModelProvider={chatState.overriddenModelProvider}
          />
        )}
      </MessageFooter>
    );

  return (
    <Hoverable.Root group="message">
      <div className="relative w-full" {...{ [GALLERY_ROOT_ATTR]: "" }}>
        <MessageNavigation
          speaker="assistant"
          actionsId={showToolbar ? actionsId : undefined}
        />
        {/* One cursor for the whole turn, across its sections. It stays until
          the answer has finished. It hides while a step runs, whose own row
          shows the work, and while the turn waits for the user. */}
        <ResponseCursorScope
          working={!isComplete}
          hidden={awaitingUser !== null || stepRunning}
        >
          {/* One flat list for the whole turn: each section's follow-up
            question, then its text, run cards and cards. */}
          <Section
            alignItems="stretch"
            gap={0}
            height="auto"
            data-chat-answer
            data-testid={isComplete ? "onyx-ai-message" : undefined}
          >
            {/* The body, then the toolbar. */}
            <Section
              alignItems="stretch"
              gap={MESSAGE_TOOLBAR_LEAD}
              height="auto"
            >
              <Section alignItems="stretch" gap={0} height="auto">
                <Response
                  items={renderedSections.flatMap((entry, sectionIndex) => {
                    const { section, segments: sectionSegments } = entry;
                    const isLastSection = sectionIndex === sections.length - 1;
                    const sectionKey = section.userMessage?.id ?? "initial";
                    // A visual that draws in last is the turn's progress: the
                    // cursor hides until text streams again.
                    const lastSegment = sectionSegments.findLast(
                      (s) =>
                        s.kind !== "extras" &&
                        s.kind !== "files" &&
                        !(s.kind === "run" && s.turnGroups.length === 0)
                    );
                    const lastOutput =
                      lastSegment?.kind === "outputs"
                        ? lastSegment.outputs.at(-1)
                        : undefined;
                    const visualDraws =
                      lastOutput?.kind === "widget" &&
                      lastOutput.state === "streaming";
                    const question: ResponseItem[] = section.userMessage
                      ? [
                          {
                            kind: "question",
                            key: "question",
                            node: (
                              <Section height="fit" alignItems="end" gap={0}>
                                <MessageNavigation speaker="user" />
                                <HumanMessageBubble
                                  content={section.userMessage.message}
                                  mentions={section.userMessage.mentions}
                                  findKey={chatFindInlineKey(
                                    nodeId,
                                    section.userMessage.id
                                  )}
                                />
                                <MessageNavigation speaker="assistant" />
                              </Section>
                            ),
                          },
                        ]
                      : [];
                    const items: ResponseItem[] = [
                      ...question,
                      ...sectionSegments
                        .flatMap(
                          (
                            segment,
                            index,
                            segments
                          ): ResponseItem | ResponseItem[] | null => {
                            switch (segment.kind) {
                              case "text": {
                                const { group } = segment;
                                return {
                                  kind: "text",
                                  key: `text-${segment.key}`,
                                  node: (
                                    <div
                                      className="overflow-x-visible focus:outline-hidden select-text cursor-text"
                                      onCopy={handleCopy}
                                    >
                                      <RendererComponent
                                        packets={group.packets}
                                        nestedCalls={group.nestedCalls}
                                        chatState={effectiveChatState}
                                        messageNodeId={nodeId}
                                        hasTimelineThinking={
                                          section.toolGroups.length > 0
                                        }
                                        onComplete={() => {
                                          if (group === lastAnswerGroup)
                                            onRenderComplete();
                                        }}
                                        restoredTextLength={visibleGroups.get(
                                          segment.key
                                        )}
                                        animate={
                                          !stopPacketSeen && isLastSection
                                        }
                                        stopPacketSeen={stopPacketSeen}
                                        stopReason={stopReason}
                                      >
                                        {(results) => (
                                          <>
                                            {results.map((r, i) => (
                                              <div key={i}>{r.content}</div>
                                            ))}
                                          </>
                                        )}
                                      </RendererComponent>
                                    </div>
                                  ),
                                };
                              }
                              case "mention":
                                return {
                                  kind: "text",
                                  key: `mention-${segment.key}`,
                                  node: (
                                    <div
                                      className={cn(index > 0 && ANSWER_GAP)}
                                    >
                                      <MentionAnswerBlock
                                        group={segment.group}
                                        mentions={parentMessage?.mentions}
                                        responseId={messageId}
                                        chatState={effectiveChatState}
                                        nodeId={nodeId}
                                        animate={
                                          !stopPacketSeen && isLastSection
                                        }
                                        stopPacketSeen={stopPacketSeen}
                                        stopReason={stopReason}
                                        llmManager={llmManager}
                                        alwaysShowFooter={alwaysShowFooter}
                                        hideFooter={hideFooter}
                                        turnControls={
                                          rootSilent &&
                                          sectionIndex === lastMentionSection &&
                                          index === lastMentionIndex(segments)
                                            ? turnRegenerate
                                            : undefined
                                        }
                                      />
                                    </div>
                                  ),
                                };
                              case "label":
                                // The chat's agent continues after the named
                                // agents' answers, under its own name.
                                return {
                                  kind: "text",
                                  key: "answer-label",
                                  node: (
                                    <div className={ANSWER_GAP}>
                                      <AnswerAgentLabel
                                        agent={effectiveChatState.agent}
                                        showDefault
                                      />
                                    </div>
                                  ),
                                };
                              case "outputs": {
                                const images = segment.outputs.filter(
                                  (output) => output.kind === "image"
                                );
                                return [
                                  ...(images.length > 0
                                    ? [
                                        {
                                          kind: "card" as const,
                                          key: segment.key,
                                          node: (
                                            <GeneratedImageGrid
                                              images={images}
                                            />
                                          ),
                                        },
                                      ]
                                    : []),
                                  ...segment.outputs.flatMap((output) =>
                                    output.kind === "widget"
                                      ? [
                                          {
                                            kind: "card" as const,
                                            key: `widget-${callStepKey(output)}`,
                                            node: (
                                              <WidgetCard
                                                title={output.title}
                                                code={output.code}
                                                state={output.state}
                                              />
                                            ),
                                          },
                                        ]
                                      : []
                                  ),
                                ];
                              }
                              case "extras":
                                return section.authErrors.flatMap(
                                  (authError, i): ResponseItem[] => {
                                    const key = `auth-error-${i}`;
                                    const connectedKey = `${sectionKey}:${key}`;
                                    if (connectedAuthErrors.has(connectedKey))
                                      return [];
                                    return [
                                      {
                                        kind: "card",
                                        key,
                                        node: (
                                          <CustomToolAuthCard
                                            toolName={authError.toolName}
                                            toolId={authError.toolId}
                                            integrationId={
                                              authError.integrationId
                                            }
                                            onConnected={() =>
                                              setConnectedAuthErrors(
                                                (prev) =>
                                                  new Set([
                                                    ...prev,
                                                    connectedKey,
                                                  ])
                                              )
                                            }
                                          />
                                        ),
                                      },
                                    ];
                                  }
                                );
                              case "files":
                                return {
                                  kind: "card",
                                  key: "files",
                                  node: (
                                    <PublishedFileCards
                                      files={section.publishedFiles}
                                    />
                                  ),
                                };
                              case "run": {
                                const runAwaitingUser = isLastSection
                                  ? awaitingUser
                                  : null;
                                // Before its first step, a working response shows
                                // the cursor. A wait for the user and a
                                // running program keep their card.
                                if (
                                  segment.turnGroups.length === 0 &&
                                  runAwaitingUser === null &&
                                  !(isLastSection && codeModeWorking)
                                ) {
                                  // After outputs, the trailing cursor is the one.
                                  const working =
                                    isLastSection &&
                                    !stopPacketSeen &&
                                    !segments.some(
                                      (s) =>
                                        s.kind === "text" ||
                                        s.kind === "mention"
                                    ) &&
                                    !endsWithRun(segments);
                                  return working ? responseCursorItem() : null;
                                }
                                const isLiveRun =
                                  segments.findLastIndex(
                                    (s) => s.kind === "run"
                                  ) === index;
                                if (!isLiveRun) {
                                  // A run that text follows has settled. A run that
                                  // an output split off can still have a
                                  // running parallel step, which keeps its own
                                  // status. Only the live run's header works.
                                  const settled =
                                    !isLastSection ||
                                    segments
                                      .slice(index + 1)
                                      .some((s) => s.kind === "text");
                                  return {
                                    kind: "run",
                                    key: `run-${segment.key}`,
                                    node: (
                                      <AgentTimeline
                                        activeWait={activeWait}
                                        turnGroups={segment.turnGroups}
                                        chatState={effectiveChatState}
                                        stopPacketSeen={
                                          stopPacketSeen || settled
                                        }
                                        stopReason={
                                          settled ? undefined : stopReason
                                        }
                                        hasDisplayContent
                                        finalAnswerComing
                                        stepOpenState={stepOpenState}
                                      />
                                    ),
                                  };
                                }
                                return {
                                  kind: "run",
                                  key: `run-${segment.key}`,
                                  node: (
                                    <AgentTimeline
                                      activeWait={activeWait}
                                      turnGroups={segment.turnGroups}
                                      chatState={effectiveChatState}
                                      stopPacketSeen={
                                        stopPacketSeen || !isLastSection
                                      }
                                      stopReason={
                                        isLastSection ? stopReason : undefined
                                      }
                                      // The empty run of a text-only section comes after
                                      // the text, which still counts.
                                      hasDisplayContent={(segment.turnGroups
                                        .length === 0
                                        ? segments
                                        : segments.slice(index + 1)
                                      ).some((s) => s.kind === "text")}
                                      processingDurationSeconds={
                                        processingDurationSeconds
                                      }
                                      finalAnswerComing={
                                        !isLastSection || pacedFinalAnswerComing
                                      }
                                      toolProcessingDuration={
                                        toolProcessingDuration
                                      }
                                      codeModeWorking={
                                        isLastSection && codeModeWorking
                                      }
                                      awaitingUser={runAwaitingUser}
                                      stepOpenState={stepOpenState}
                                      isFirstRun={
                                        sectionIndex === 0 &&
                                        !segments
                                          .slice(0, index)
                                          .some(
                                            (s) =>
                                              s.kind === "run" &&
                                              s.turnGroups.length > 0
                                          )
                                      }
                                    />
                                  ),
                                };
                              }
                            }
                          }
                        )
                        .filter((item): item is ResponseItem => item !== null),
                      ...(isLastSection &&
                      !stopPacketSeen &&
                      awaitingUser === null &&
                      endsWithRun(sectionSegments)
                        ? [responseCursorItem({ hidden: visualDraws })]
                        : []),
                      ...statusLines(isLastSection),
                    ];
                    // Keys are unique across sections; the turn's one cursor keeps
                    // its own key, which `Response` looks for.
                    return items.map((item) =>
                      item.key === RESPONSE_CURSOR_KEY
                        ? item
                        : { ...item, key: `${sectionKey}:${String(item.key)}` }
                    );
                  })}
                />
              </Section>
              {footer}
            </Section>
            {/* At the end of the response, live and after a reload: the
                next message continues from the summary. */}
            {contextCompacted && <ContextCompactedDivider />}
          </Section>
        </ResponseCursorScope>
      </div>
    </Hoverable.Root>
  );
}, arePropsEqual);

export default AgentMessage;

/** The text length of each group within the first `count` packets. */
function countVisibleText(
  rawPackets: Packet[],
  count: number
): Map<string, number> {
  const groups = new Map<string, number>();
  for (const packet of rawPackets.slice(0, count)) {
    const key = getToolKey(
      packet.placement.turn_index,
      packet.placement.tab_index
    );
    const textLength =
      packet.obj.type === PacketType.MESSAGE_DELTA ||
      packet.obj.type === PacketType.MESSAGE_START
        ? (packet.obj.content?.length ?? 0)
        : 0;
    groups.set(key, (groups.get(key) ?? 0) + textLength);
  }
  return groups;
}

/**
 * The section ends with a run, or with the outputs a run's last step made:
 * the turn's cursor waits under them, while the steps run and until what
 * comes next. Its slot stays as an output arrives, so it moves down with the
 * output instead of fading out over it.
 */
function endsWithRun(segments: SectionSegment[]): boolean {
  // Auth cards that arrive before the answer sit after the run; the run
  // still ends the section, so the cursor keeps its slot under them.
  // An empty run renders nothing once text or outputs precede it.
  const last = segments.findLast(
    (s) =>
      s.kind !== "extras" && !(s.kind === "run" && s.turnGroups.length === 0)
  );
  return (
    last?.kind === "outputs" ||
    (last?.kind === "run" && last.turnGroups.length > 0)
  );
}

type SectionSegment =
  | { kind: "run"; key: string; turnGroups: TurnGroup[] }
  | { kind: "text"; key: string; group: GroupedPacket }
  /** A named agent's answer, which the server runs at the first step. */
  | { kind: "mention"; key: string; group: GroupedPacket }
  /** The chat agent's name, before its own output after the answers. */
  | { kind: "label" }
  /** The images and visuals that one step made, right after it. */
  | { kind: "outputs"; key: string; outputs: PlacedOutput[] }
  /** Auth cards, which lead the section's answer. */
  | { kind: "extras" }
  /** Files from every publishing call, after the ended section's answer. */
  | { kind: "files" };

/** Above an answer under an agent's name that follows other items: with the
 * column's 0.5rem gap, the 2rem that separates one answer from the next
 * message. */
const ANSWER_GAP = "mbs-6";

/** The index of a section's last named answer, or -1. */
function lastMentionIndex(segments: SectionSegment[]): number {
  return segments.findLastIndex((segment) => segment.kind === "mention");
}

/** A turn whose steps only think: no tool call, no text. */
const REASONING_PACKET_TYPES: ReadonlySet<string> = new Set([
  PacketType.REASONING_START,
  PacketType.REASONING_DELTA,
  PacketType.REASONING_DONE,
  PacketType.SECTION_END,
]);

function isReasoningOnly(group: TurnGroup): boolean {
  return group.steps.every((step) =>
    step.packets.every((packet) => REASONING_PACKET_TYPES.has(packet.obj.type))
  );
}

/** The packet turn of a timeline turn; code mode renumbers timeline turns. */
function packetTurn(group: TurnGroup): number {
  const step = group.steps[0];
  return step ? parseToolKey(step.groupKey).turn_index : group.turnIndex;
}

/** The key of a section's first run, and of its waiting card before that. */
const LIVE_RUN_KEY = "live";

/** The key of the step that shows a call, direct or made by a program. */
function callStepKey(call: ToolCallPlacement): string {
  const callKey = getToolKey(call.turnIndex, call.tabIndex);
  return call.subTurnIndex === null
    ? callKey
    : `${callKey}-${call.subTurnIndex}`;
}

/**
 * Lays out one response section in turn order: steps, their outputs (images
 * and visuals) and text. Consecutive steps form one run; an output ends the
 * run of its step to show right after it.
 */
function buildSectionSegments(
  section: ResponseSection,
  allTurnGroups: TurnGroup[],
  ended: boolean,
  quietEnd = false,
  // An earlier section of the turn holds a named agent's answer.
  afterMentions = false
): SectionSegment[] {
  const revealed = new Set(
    section.toolGroups.flatMap((group) => group.steps.map((step) => step.key))
  );
  // Text between steps shows once every earlier step of the section is
  // revealed. An earlier section's steps never gate it.
  const interim = section.interimGroups.filter((text) =>
    allTurnGroups.every(
      (group) =>
        packetTurn(group) < section.turnIndex ||
        packetTurn(group) >= text.turn_index ||
        group.steps.every((step) => revealed.has(step.key))
    )
  );

  // Each output follows the step that made it: a direct call's step is keyed
  // by its turn and tab, a code mode program's call by the program's key and
  // the call's sub-turn. An output whose step is not shown yet follows its
  // turn instead.
  const outputsByStep = new Map<string, PlacedOutput[]>();
  const outputsByTurn = new Map<number, PlacedOutput[]>();
  for (const output of section.outputs) {
    const stepKey = callStepKey(output);
    if (revealed.has(stepKey)) {
      outputsByStep.set(stepKey, [
        ...(outputsByStep.get(stepKey) ?? []),
        output,
      ]);
    } else {
      outputsByTurn.set(output.turnIndex, [
        ...(outputsByTurn.get(output.turnIndex) ?? []),
        output,
      ]);
    }
  }

  // At one turn, the steps come first, each before its outputs, then the
  // turn's other outputs and its text.
  type Item =
    | { turn: number; rank: 0; mention: GroupedPacket }
    | { turn: number; rank: 0; group: TurnGroup }
    | { turn: number; rank: 1; outputs: PlacedOutput[] }
    | { turn: number; rank: 2; text: GroupedPacket };
  const items: Item[] = [
    ...section.mentionGroups.map((mention) => ({
      turn: mention.turn_index,
      rank: 0 as const,
      mention,
    })),
    ...section.toolGroups.map((group) => ({
      turn: packetTurn(group),
      rank: 0 as const,
      group,
    })),
    ...Array.from(outputsByTurn, ([turn, outputs]) => ({
      turn,
      rank: 1 as const,
      outputs,
    })),
    ...[...interim, ...section.displayGroups].map((text) => ({
      turn: text.turn_index,
      rank: 2 as const,
      text,
    })),
  ].sort((a, b) => a.turn - b.turn || a.rank - b.rank);

  const segments: SectionSegment[] = [];
  for (const item of items) {
    if ("mention" in item) {
      segments.push({
        kind: "mention",
        key: getToolKey(item.mention.turn_index, item.mention.tab_index),
        group: item.mention,
      });
    } else if ("text" in item) {
      segments.push({
        kind: "text",
        key: getToolKey(item.text.turn_index, item.text.tab_index),
        group: item.text,
      });
    } else if ("outputs" in item) {
      segments.push({
        kind: "outputs",
        key: `outputs-${item.turn}`,
        outputs: item.outputs,
      });
    } else {
      const pushRun = (group: TurnGroup) => {
        const last = segments[segments.length - 1];
        if (last?.kind === "run") last.turnGroups.push(group);
        else
          segments.push({
            kind: "run",
            // The first run keeps the waiting card's key, so a wait for the
            // user becomes that run's card instead of being replaced by a
            // new one.
            key: segments.some((s) => s.kind === "run")
              ? (group.steps[0]?.key ?? String(item.turn))
              : LIVE_RUN_KEY,
            turnGroups: [group],
          });
      };
      let steps: TransformedStep[] = [];
      for (const step of item.group.steps) {
        steps.push(step);
        const outputs = outputsByStep.get(step.key);
        if (outputs === undefined) continue;
        pushRun({ ...item.group, steps });
        segments.push({ kind: "outputs", key: `outputs-${step.key}`, outputs });
        steps = [];
      }
      if (steps.length > 0) pushRun({ ...item.group, steps });
    }
  }

  const lastMention = segments.findLastIndex((s) => s.kind === "mention");
  // A named agent's outputs, such as its images, are not the chat agent's.
  const mentionCalls = new Set(
    section.mentionGroups.map((group) =>
      getToolKey(group.turn_index, group.tab_index)
    )
  );
  const ownOutputs = (outputs: PlacedOutput[]) =>
    outputs.some(
      (output) =>
        !mentionCalls.has(getToolKey(output.turnIndex, output.tabIndex))
    );
  // The chat agent's own output: its text, outputs and steps.
  const isOwn = (s: SectionSegment) =>
    s.kind === "text" ||
    (s.kind === "outputs" && ownOutputs(s.outputs)) ||
    (s.kind === "run" && s.turnGroups.length > 0);
  // After the named answers, and after input that the user sent below them,
  // the chat agent's own output shows under its name.
  if (lastMention !== -1 || afterMentions) {
    if (lastMention !== -1 || quietEnd) {
      // The chat agent's thinking shows only when its own step or text
      // follows: a root that adds nothing shows nothing, while it streams
      // and on reload. A turn that the server ends quietly (`QuietEnd`)
      // hides its own steps, which only read, and the text of the step that
      // ended it (a root that calls end_turn), once it ends.
      const lastOwn = segments.findLastIndex(
        (s, i) =>
          i > lastMention &&
          isOwn(s) &&
          !(s.kind === "run" && s.turnGroups.every(isReasoningOnly))
      );
      const keepAfter = quietEnd ? lastMention : Math.max(lastMention, lastOwn);
      for (let i = segments.length - 1; i > keepAfter; i--) {
        const kind = segments[i]?.kind;
        if (kind === "run" || (quietEnd && kind === "text"))
          segments.splice(i, 1);
      }
    }
    const own = segments.findIndex((s, i) => i > lastMention && isOwn(s));
    if (own !== -1) segments.splice(own, 0, { kind: "label" });
  }

  if (section.authErrors.length > 0) {
    // The extras lead the answer: the text after the last run.
    const lastRun = segments.findLastIndex((s) => s.kind === "run");
    const answer = segments.findIndex(
      (s, i) => i > lastRun && s.kind === "text"
    );
    segments.splice(answer === -1 ? segments.length : answer, 0, {
      kind: "extras",
    });
  }
  // The last run holds the live header. Without a run, an empty one shows the
  // cursor while the response works, and a card while a program runs or the
  // response waits for the user.
  if (!segments.some((s) => s.kind === "run")) {
    segments.push({ kind: "run", key: LIVE_RUN_KEY, turnGroups: [] });
  }
  if (ended && section.publishedFiles.length > 0) {
    segments.push({ kind: "files" });
  }
  return segments;
}
