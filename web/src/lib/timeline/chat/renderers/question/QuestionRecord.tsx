"use client";

import { useMemo } from "react";
import { useFormatter, useTranslations } from "next-intl";
import { Text } from "@opal/components";
import { Section } from "@opal/layouts";
import {
  localDateTime,
  type ToolQuestionEntry,
} from "@/lib/chat/toolQuestions";

export interface QuestionRecordLine {
  id: string;
  question: string;
  answer: string | null;
}

/**
 * The record of a call's questions: each question with its answer, or a form
 * field with its value, and how the questions ended (`doneStatus`, null
 * while they wait).
 */
export function useQuestionRecord(entries: ToolQuestionEntry[]): {
  lines: QuestionRecordLine[];
  doneStatus: string | null;
} {
  const t = useTranslations("chat.messages.toolQuestion");
  const format = useFormatter();
  return useMemo(() => {
    const lines = entries.flatMap(({ request, resolution }) =>
      request.questions.map((item) => {
        const answer = resolution?.answers?.find(
          (entry) => entry.question_id === item.id
        );
        const option = answer?.option_labels?.length
          ? format.list(answer.option_labels)
          : null;
        // A form field's answer is its value; a time shows in local time.
        const time =
          item.input?.format === "date-time" && answer?.value
            ? localDateTime(answer.value).replace("T", " ")
            : "";
        const note = answer?.user_note ?? (time || answer?.value) ?? null;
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
            : resolutions.some(
                  (resolution) => resolution.outcome === "declined"
                )
              ? t("record.declined")
              : t("record.cancelled");
    return { lines, doneStatus };
  }, [entries, format, t]);
}

interface QuestionRecordLinesProps {
  lines: QuestionRecordLine[];
}

/** Each question of a record over its answer. */
export function QuestionRecordLines({ lines }: QuestionRecordLinesProps) {
  return (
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
  );
}
