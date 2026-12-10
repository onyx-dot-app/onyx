"use client";

import { type ComponentProps, useEffect, useMemo } from "react";
import { useFormatter, useTranslations } from "next-intl";
import { Text } from "@opal/components";
import { Section } from "@opal/layouts";
import { type Packet, PacketType } from "@/app/app/services/streamingModels";
import type { MessageRenderer } from "@/lib/timeline/chat/message/messageComponents/types";
import { readToolQuestions } from "@/lib/chat/toolQuestions";
import { STEP_ICONS } from "@/lib/timeline/icons";

/** Whether the packets hold the agent's own questions to the user. */
export function isQuestionPacket(packet: Packet): boolean {
  return packet.obj.type === PacketType.TOOL_QUESTION_REQUEST;
}

/**
 * The agent's questions to the user, as a step. Its title counts the
 * questions while they wait, then the answered questions or the outcome; its
 * body pairs each question with its answer. The requests dock takes the
 * answers.
 */
export function QuestionToolRenderer({
  packets,
  onComplete,
  children,
}: ComponentProps<MessageRenderer<Packet, {}>>) {
  const t = useTranslations("chat.messages.toolQuestion");
  const format = useFormatter();
  const entries = readToolQuestions(packets).entries;
  const isComplete = packets.some(
    (packet) => packet.obj.type === PacketType.SECTION_END
  );

  useEffect(() => {
    if (isComplete) onComplete();
  }, [isComplete, onComplete]);

  const { lines, doneStatus } = useMemo(() => {
    const lines = entries.flatMap(({ request, resolution }) =>
      request.questions.map((item) => {
        const answer = resolution?.answers?.find(
          (entry) => entry.question_id === item.id
        );
        const option = answer?.option_labels.length
          ? format.list(answer.option_labels)
          : null;
        const note = answer?.user_note ?? null;
        return {
          id: `${request.question_request_id}-${item.id}`,
          question: item.question,
          answer:
            option && note
              ? t("record.optionAndNote", { option, note })
              : (option ?? note),
        };
      })
    );
    const resolutions = entries.flatMap(({ resolution }) =>
      resolution ? [resolution] : []
    );
    const doneStatus =
      resolutions.length === 0
        ? null
        : resolutions.some((resolution) => resolution.answers)
          ? t("record.answeredCount", {
              count: lines.filter((line) => line.answer).length,
            })
          : resolutions.some((resolution) => resolution.outcome === "answered")
            ? t("record.answeredInChat")
            : t("record.cancelled");
    return { lines, doneStatus };
  }, [entries, format, t]);

  return children([
    {
      icon: STEP_ICONS.request,
      status: t("step.name", { count: lines.length }),
      neutralStatus: t("step.name", { count: lines.length }),
      doneStatus,
      supportsCollapsible: true,
      content: (
        <Section gap={3} alignItems="stretch" height="auto">
          {lines.map((line) => (
            <Section key={line.id} gap={0.5} alignItems="stretch" height="auto">
              <Text
                as="p"
                font="secondary-body"
                color="text-03"
                wordWrap="wrap-anywhere"
              >
                {line.question}
              </Text>
              {line.answer && (
                <Text
                  as="p"
                  font="main-ui-body"
                  color="text-05"
                  wordWrap="wrap-anywhere"
                >
                  {line.answer}
                </Text>
              )}
            </Section>
          ))}
        </Section>
      ),
    },
  ]);
}
