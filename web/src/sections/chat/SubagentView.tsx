"use client";

// Adapted from T3 Code (MIT, github.com/pingdotgg/t3code).

import { useLayoutEffect, useRef } from "react";
import { useTranslations } from "next-intl";
import { Button, Text } from "@opal/components";
import { Section } from "@opal/layouts";
import { SvgArrowLeft, SvgSquare } from "@opal/icons";
import type { IconProps } from "@opal/types";
import { ChatMessageLoader } from "@opal/loaders";
import { formatDurationSeconds } from "@opal/time";
import { cn } from "@opal/utils";
import type { MinimalOnyxDocument } from "@/lib/search/types";
import { useActiveAgent, useAgent } from "@/lib/agents/hooks";
import type { MinimalAgent } from "@/lib/agents/types";
import {
  useChatSubagents,
  useIsSharedChat,
  useSubagentTranscript,
} from "@/lib/chat/hooks";
import { CHAT_COLUMN_WIDTH, CHAT_GUTTER } from "@/lib/chat/layout";
import {
  isLiveSubagent,
  SubagentPathContext,
  subagentStartedAt,
  subagentState,
  useSubagentNavigation,
} from "@/lib/chat/subagents";
import type { ChatSubagent } from "@onyx-ai/shared/api";
import { STEP_ICONS } from "@/lib/timeline/icons";
import { useStreamingDuration } from "@/lib/timeline/useStreamingDuration";
import HumanMessage from "@/lib/timeline/chat/message/HumanMessage";
import AgentMessage from "@/lib/timeline/chat/message/messageComponents/AgentMessage";
import { ErrorBanner } from "@/lib/timeline/chat/message/ErrorBanner";

function FilledSquare(props: IconProps) {
  return <SvgSquare {...props} fill="currentColor" />;
}

const MAX_PARENT_TITLE = 32;

interface ParentDividerProps {
  // The parent chat's title; none while it has none
  parentTitle: string | null;
}

/** The way back to the parent in a shared chat, which has no subagent bar. */
function ParentDivider({ parentTitle }: ParentDividerProps) {
  const t = useTranslations("chat.subagents.view");
  const { openParent } = useSubagentNavigation();
  return (
    <div className="pt-3 pb-6 sm:pt-4">
      <Section flexDirection="row" gap={2} height="fit">
        <span aria-hidden className="h-px flex-1 bg-border-01" />
        <Button
          icon={STEP_ICONS.agent}
          prominence="secondary"
          rounding="full"
          size="xs"
          tooltip={t("openParentChat")}
          aria-label={t("openParentChat")}
          onClick={openParent}
        >
          {parentTitle
            ? t("parentOf", {
                // The button does not truncate; this fits a phone's width
                title:
                  parentTitle.length > MAX_PARENT_TITLE
                    ? `${parentTitle.slice(0, MAX_PARENT_TITLE - 1)}…`
                    : parentTitle,
              })
            : t("parent")}
        </Button>
        <span aria-hidden className="h-px flex-1 bg-border-01" />
      </Section>
    </div>
  );
}

interface SubagentViewProps {
  sessionId: string;
  agentId: string;
  parentTitle: string | null;
  setPresentingDocument: (document: MinimalOnyxDocument) => void;
  /** The chat's agent, when the page has it: a shared chat's reader may have
   *  no agent of their own. Otherwise the user's active agent. A subagent
   *  that runs another agent shows that agent when the viewer can load it. */
  persona?: MinimalAgent;
}

/**
 * A subagent of the open chat in the main view: its conversation, read-only, the
 * running response live from its stream. It keeps to the end while it grows,
 * unless the user scrolled up.
 */
export function SubagentView({
  sessionId,
  agentId,
  parentTitle,
  setPresentingDocument,
  persona: chatPersona,
}: SubagentViewProps) {
  const t = useTranslations("chat.subagents.view");
  const shared = useIsSharedChat();
  const { agents } = useChatSubagents(sessionId);
  const agent = agents.find((candidate) => candidate.id === agentId);
  const { messages, loading, failed } = useSubagentTranscript(
    sessionId,
    agentId,
    agent?.stream_id ?? null,
    agent?.latest_run_id ?? null
  );
  const activeAgent = useActiveAgent();
  const { agent: subagentPersona } = useAgent(agent?.persona_id ?? null);
  const persona = subagentPersona ?? chatPersona ?? activeAgent;
  const scroller = useRef<HTMLDivElement>(null);
  const content = useRef<HTMLDivElement>(null);
  const atEnd = useRef(true);
  // Steps reveal one at a time, so the content grows between message updates
  useLayoutEffect(() => {
    const element = scroller.current;
    if (!element || !content.current) return;
    const observer = new ResizeObserver(() => {
      if (element.scrollHeight <= element.clientHeight) atEnd.current = true;
      if (atEnd.current) element.scrollTop = element.scrollHeight;
    });
    observer.observe(content.current);
    return () => observer.disconnect();
  }, []);
  // A failed refresh keeps the transcript it has
  const empty = messages.length === 0 && (failed || !loading);

  return (
    <div
      ref={scroller}
      data-testid="subagent-view"
      data-chat-scroll
      className="w-full flex-1 min-h-0 overflow-y-auto overflow-x-hidden default-scrollbar"
      onScroll={(event) => {
        const element = event.currentTarget;
        atEnd.current =
          element.scrollHeight - element.scrollTop - element.clientHeight < 32;
      }}
    >
      <div ref={content} className={cn("w-full", CHAT_GUTTER)}>
        <div className={cn("w-full mx-auto pb-8", CHAT_COLUMN_WIDTH)}>
          {shared ? (
            <ParentDivider parentTitle={parentTitle} />
          ) : (
            <div aria-hidden className="h-3 sm:h-4" />
          )}
          {messages.length === 0 && loading && !failed ? (
            <Section gap={1} alignItems="stretch" height="fit">
              <ChatMessageLoader orientation="end" />
              <ChatMessageLoader orientation="start" />
            </Section>
          ) : empty ? (
            <Section padding={1} height="fit">
              <Text font="secondary-body" color="text-03">
                {failed ? t("failed") : t("empty")}
              </Text>
            </Section>
          ) : (
            <SubagentPathContext.Provider value={agent?.path ?? "/root"}>
              {/* 64px between messages, as in the main chat */}
              <Section gap={16} alignItems="stretch" height="auto">
                {persona &&
                  messages.map((message) => {
                    if (message.type === "user")
                      return (
                        <HumanMessage
                          key={message.nodeId}
                          content={message.message}
                          files={message.files}
                          setPresentingDocument={setPresentingDocument}
                          nodeId={message.nodeId}
                        />
                      );
                    if (
                      message.type === "assistant" ||
                      message.type === "error"
                    )
                      return (
                        <div key={message.nodeId}>
                          {(message.type !== "error" ||
                            message.packets.length > 0) && (
                            <AgentMessage
                              rawPackets={message.packets}
                              packetCount={message.packets.length}
                              chatState={{
                                agent: persona,
                                docs: message.documents,
                                citations: message.citations,
                                setPresentingDocument,
                              }}
                              nodeId={message.nodeId}
                              llmManager={null}
                              hideFooter
                              disableTTS
                            />
                          )}
                          {message.type === "error" && (
                            <ErrorBanner
                              error={message.errorMessage ?? ""}
                              errorCode={message.errorCode ?? undefined}
                              isRetryable={false}
                              details={message.errorDetails ?? undefined}
                            />
                          )}
                        </div>
                      );
                    return null;
                  })}
              </Section>
            </SubagentPathContext.Provider>
          )}
        </div>
      </div>
      <div aria-hidden className="h-(--app-composer-height)" />
    </div>
  );
}

interface StatusText {
  text: string;
  // Without its time, so it does not tick
  announcement: string;
}

/** The agent's state as the bar says it. */
function useStatusText(agent: ChatSubagent): StatusText {
  const t = useTranslations("chat.subagents");
  const live = isLiveSubagent(agent);
  const startedAt = live ? (subagentStartedAt(agent) ?? undefined) : undefined;
  const elapsed = useStreamingDuration(live, startedAt);
  const state = subagentState(agent);
  const label = t(`status.${state}`);
  const text =
    (state === "running" || state === "waiting") && startedAt !== undefined
      ? t(`timedStatus.${state}`, {
          elapsed: formatDurationSeconds(Math.max(1, elapsed)),
        })
      : state === "completed" && typeof agent.duration_seconds === "number"
        ? t("timedStatus.completed", {
            elapsed: formatDurationSeconds(Math.max(1, agent.duration_seconds)),
          })
        : label;
  return { text, announcement: label };
}

interface SubagentStatusProps {
  agent: ChatSubagent;
}

/** The bar's end: the state, and its announcement. */
function SubagentStatus({ agent }: SubagentStatusProps) {
  const t = useTranslations("chat.subagents.bar");
  const { text, announcement } = useStatusText(agent);
  return (
    <>
      <span role="status" className="sr-only">
        {agent.model
          ? t("announcement", { model: agent.model, status: announcement })
          : t("announcementUnnamed", { status: announcement })}
      </span>
      {/* The 4px end margin ends the text with the step chevrons' glyphs,
          as the back icon starts on the step icons' rail. */}
      <span aria-hidden className="mt-0.5 me-1 shrink-0 tabular-nums">
        <Text as="p" font="main-ui-muted" color="text-03" maxLines={1}>
          {text}
        </Text>
      </span>
    </>
  );
}

interface SubagentBarProps {
  sessionId: string;
  agentId: string;
}

/**
 * What stands where the composer would for a subagent, until subagents can
 * be replied to: the way back to the parent chat, the model over that it
 * runs on its own, its Stop while it runs, and its state at the end.
 */
export function SubagentBar({ sessionId, agentId }: SubagentBarProps) {
  const t = useTranslations("chat.subagents.bar");
  const tAgents = useTranslations("chat.activity.agents");
  const { agents, stopAgent } = useChatSubagents(sessionId);
  const { openParent } = useSubagentNavigation();
  const agent = agents.find((candidate) => candidate.id === agentId);
  const live = agent !== undefined && isLiveSubagent(agent);
  return (
    // The back icon sits on the step icon rail and the text on the step text
    // rail; icon, text and status align to the first text line.
    <div
      data-testid="subagent-bar"
      // Positioned, as the composer is, so its shadow paints over the fade above.
      className="relative w-full rounded-16 bg-background-neutral-00 shadow-box-01 ps-2.5 pe-2 py-2.5"
    >
      <Section flexDirection="row" alignItems="start" gap={2} height="fit">
        <Button
          icon={SvgArrowLeft}
          prominence="tertiary"
          size="sm"
          tooltip={t("openParent")}
          aria-label={t("openParent")}
          onClick={openParent}
        />
        <Section
          // Stretched, so a long model name is cut at the column's width.
          alignItems="stretch"
          justifyContent="start"
          gap={0}
          height="fit"
          grow={1}
          className="min-w-0 mt-0.5"
        >
          {agent?.model && (
            <Text
              as="p"
              font="main-ui-body"
              color="text-05"
              maxLines={1}
              overflowTooltip
            >
              {agent.model}
            </Text>
          )}
          {agent && (
            <Text as="p" font="secondary-body" color="text-03" maxLines={1}>
              {t("runsOnItsOwn")}
            </Text>
          )}
        </Section>
        {live && (
          <Button
            icon={FilledSquare}
            variant="danger"
            prominence="tertiary"
            size="sm"
            tooltip={tAgents("stopTooltip")}
            aria-label={tAgents("stop", {
              name: agent.path.replace(/^\/root\//, ""),
            })}
            onClick={() => void stopAgent(agentId)}
          />
        )}
        {agent && <SubagentStatus agent={agent} />}
      </Section>
    </div>
  );
}
