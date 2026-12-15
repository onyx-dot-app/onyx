"use client";

import { type ComponentProps, useEffect } from "react";
import { useTranslations } from "next-intl";
import { type Packet, PacketType } from "@/app/app/services/streamingModels";
import type { MessageRenderer } from "@/lib/timeline/chat/message/messageComponents/types";
import { readToolQuestions } from "@/lib/chat/toolQuestions";
import {
  QuestionRecordLines,
  useQuestionRecord,
} from "@/lib/timeline/chat/renderers/question/QuestionRecord";
import { STEP_ICONS } from "@/lib/timeline/icons";

/** Whether the packets hold the agent's own questions to the user. */
export function isQuestionPacket(packet: Packet): boolean {
  return packet.obj.type === PacketType.TOOL_QUESTION_REQUEST;
}

/**
 * The agent's questions to the user, as a step. Its title counts the
 * questions while they wait, then the answered questions or the outcome; its
 * body pairs each question with its answer, or a form field with its value.
 * The requests dock takes the answers.
 */
export function QuestionToolRenderer({
  packets,
  onComplete,
  children,
}: ComponentProps<MessageRenderer<Packet, {}>>) {
  const t = useTranslations("chat.messages.toolQuestion");
  const { lines, doneStatus } = useQuestionRecord(
    readToolQuestions(packets).entries
  );
  const isComplete = packets.some(
    (packet) => packet.obj.type === PacketType.SECTION_END
  );

  useEffect(() => {
    if (isComplete) onComplete();
  }, [isComplete, onComplete]);

  return children([
    {
      icon: STEP_ICONS.request,
      status: t("step.name", { count: lines.length }),
      doneStatus,
      supportsCollapsible: true,
      content: <QuestionRecordLines lines={lines} />,
    },
  ]);
}
