"use client";

import { type ReactNode, useContext, useMemo, useState } from "react";
import { useTranslations } from "next-intl";
import { Button, Text } from "@opal/components";
import { Section } from "@opal/layouts";
import { MESSAGE_TOOLBAR_LEAD } from "@/lib/chat/layout";
import { SvgArrowUpRight } from "@opal/icons";
import { PacketType, StopReason } from "@/app/app/services/streamingModels";
import type { CitationMap } from "@/app/app/types";
import { createCitationResolver } from "@/lib/timeline/chat/message/tableCopyUtils";
import { useAgents } from "@/lib/agents/hooks";
import { useSpawnedSubagents } from "@/lib/chat/hooks";
import {
  SubagentLinksContext,
  mentionedAgentSubagentName,
  useSubagentNavigation,
} from "@/lib/chat/subagents";
import type { MessageMention } from "@/lib/chat/types";
import type { GroupedPacket } from "@/lib/timeline/chat/hooks/packetProcessor";
import type { FullChatState } from "@/lib/timeline/chat/message/messageComponents/types";
import { RendererComponent } from "@/lib/timeline/chat/message/messageComponents/renderMessageComponent";
import {
  answerToClipboard,
  handleCopy,
} from "@/lib/timeline/chat/message/copyingUtils";
import MessageFooter from "@/lib/timeline/chat/message/MessageFooter";
import MessageToolbar from "@/lib/timeline/chat/message/messageComponents/MessageToolbar";
import type { FeedbackType } from "@/app/app/types";
import type { LlmManager } from "@/lib/hooks";
import {
  mentionAnswerText,
  mentionedAgent,
  readMentionAnswer,
} from "@/lib/timeline/chat/renderers/agent/mentionAnswers";
import AnswerAgentLabel, {
  withLoadableImage,
} from "@/sections/chat/AnswerAgentLabel";

const NO_CALLS: never[] = [];
const DONE = () => {};
const NO_MESSAGE = () => undefined;

/** The citation numbers of one named agent's answer, from its call's
 * packets. */
export function groupCitations(group: GroupedPacket): CitationMap {
  const citations: CitationMap = {};
  for (const packet of group.streamPackets) {
    if (packet.obj.type === PacketType.CITATION_INFO)
      citations[packet.obj.citation_number] = packet.obj.document_id;
  }
  return citations;
}

interface MentionAnswerBlockProps {
  /** The call that ran the agent, with the agent's steps nested. */
  group: GroupedPacket;
  /** What the question named, which holds each agent's name. */
  mentions: readonly MessageMention[] | undefined;
  /** The root response's id: the agent's path in the chat names it. */
  responseId: number | undefined;
  chatState: FullChatState;
  nodeId: number;
  animate: boolean;
  stopPacketSeen: boolean;
  stopReason?: StopReason;
  /** The chat's model control: without it (a subagent's view) the answer
   * takes no feedback, as the toolbar of every answer. */
  llmManager: LlmManager | null;
  /** Shows the toolbar at rest, as on the latest answer. */
  alwaysShowFooter?: boolean;
  /** No toolbar, as the turn's own footer hides it (a replay or a preview). */
  hideFooter?: boolean;
  /** The turn's own controls, such as Regenerate, after the last named
   * answer's when the chat's agent wrote nothing: one row for the turn. */
  turnControls?: ReactNode;
}

/**
 * The answer of an agent that the question named with `@`, in full, under
 * the agent's name and avatar, as a normal answer shows. A failed agent
 * shows its error under its name. A stopped agent keeps the text it wrote.
 * The agent's other work opens from a small control beside its name.
 */
export default function MentionAnswerBlock({
  group,
  mentions,
  responseId,
  chatState,
  nodeId,
  animate,
  stopPacketSeen,
  stopReason,
  llmManager,
  alwaysShowFooter,
  hideFooter = false,
  turnControls,
}: MentionAnswerBlockProps) {
  const t = useTranslations("chat.messages.mentionAnswer");
  const tStatus = useTranslations("chat.subagents.status");
  const answer = readMentionAnswer(group);
  const { agents } = useAgents();
  const named = mentionedAgent(answer.agentId, mentions, agents);
  const agent = withLoadableImage(
    {
      ...named,
      id: named?.id ?? -1,
      name: named?.name || t("unknownAgent"),
    },
    agents
  );
  const links = useContext(SubagentLinksContext);
  const { open } = useSubagentNavigation();
  const {
    agents: [subagent],
  } = useSpawnedSubagents(
    answer.agentId !== null && responseId !== undefined
      ? [mentionedAgentSubagentName(answer.agentId, responseId)]
      : []
  );
  const text = mentionAnswerText(answer);
  const ended = answer.complete || stopPacketSeen;
  // The agent numbers its citations in its own run, so its answer resolves
  // them with its own map, not the turn's.
  const ownChatState = useMemo(
    () => ({ ...chatState, citations: groupCitations(group) }),
    [chatState, group]
  );

  // Feedback goes to the agent's own answer, which the chat's message tree
  // does not hold: the agents list gives the saved vote, and a vote here
  // replaces it.
  const [voted, setVoted] = useState<FeedbackType | null | undefined>();
  const saved = subagent?.current_feedback;
  const feedback =
    voted !== undefined
      ? voted
      : saved === "like" || saved === "dislike"
        ? saved
        : null;
  const openWork = links && subagent !== undefined && (
    <Button
      icon={SvgArrowUpRight}
      prominence="tertiary"
      size="md"
      tooltip={t("open", { name: agent.name })}
      aria-label={t("open", { name: agent.name })}
      onClick={() => open(subagent)}
      data-testid="mention-answer-open"
    />
  );

  return (
    <Section
      alignItems="stretch"
      justifyContent="start"
      gap={MESSAGE_TOOLBAR_LEAD}
      height="fit"
      data-testid="mention-answer"
      data-agent-id={answer.agentId ?? undefined}
    >
      {/* The body. */}
      <Section alignItems="stretch" justifyContent="start" gap={0} height="fit">
        <AnswerAgentLabel agent={agent} />
        {answer.textCalls.map((call) => (
          <div
            key={call.subTurnIndex}
            className="overflow-x-visible focus:outline-hidden select-text cursor-text"
            onCopy={handleCopy}
          >
            <RendererComponent
              packets={call.packets}
              nestedCalls={NO_CALLS}
              chatState={ownChatState}
              messageNodeId={nodeId}
              onComplete={DONE}
              animate={animate && !call.complete}
              stopPacketSeen={stopPacketSeen || call.complete}
              stopReason={stopReason}
            >
              {(results) => (
                <>
                  {results.map((result, index) => (
                    <div key={index}>{result.content}</div>
                  ))}
                </>
              )}
            </RendererComponent>
          </div>
        ))}
        {answer.failed ? (
          <Text
            as="p"
            font="secondary-body"
            color="status-error-05"
            data-testid="mention-answer-error"
          >
            {t("failed", { name: agent.name })}
          </Text>
        ) : (
          !text && (
            <Text as="p" font="secondary-body" color="text-03">
              {tStatus(
                !ended ? "running" : answer.answered ? "completed" : "stopped"
              )}
            </Text>
          )
        )}
      </Section>
      {ended && !hideFooter && (text || openWork || turnControls) && (
        <MessageFooter
          alwaysShow={alwaysShowFooter}
          // The answer's text is inset in the turn; its toolbar lines up
          // with the turn's own.
          className="-ms-1"
          data-testid="mention-answer-footer"
        >
          <MessageToolbar
            nodeId={nodeId}
            messageId={subagent?.answer_run_id ?? undefined}
            includeMessageSwitcher={false}
            currentMessageInd={null}
            getPreviousMessage={NO_MESSAGE}
            getNextMessage={NO_MESSAGE}
            getCopyContent={() =>
              answerToClipboard(
                [text],
                createCitationResolver(
                  ownChatState.docs ?? [],
                  ownChatState.citations
                )
              )
            }
            getSpokenText={() => text}
            navigationOnly={!text}
            currentFeedback={feedback}
            onFeedbackSaved={setVoted}
            llmManager={subagent === undefined ? null : llmManager}
            trailing={
              <>
                {openWork}
                {turnControls}
              </>
            }
          />
        </MessageFooter>
      )}
    </Section>
  );
}
