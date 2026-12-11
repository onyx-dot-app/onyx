"use client";

// Adapted from T3 Code (MIT, github.com/pingdotgg/t3code).
import { memo, useEffect, useId, useRef, useState } from "react";
import { useFormatter, useTranslations } from "next-intl";
import { Button, InputTypeIn, SelectCard, Text } from "@opal/components";
import { Content, Section } from "@opal/layouts";
import { cn, richNodes } from "@opal/utils";
import { SvgCheckSquare, SvgLoader, SvgSquare } from "@opal/icons";
import CometEdge from "@/refresh-components/CometEdge";
import MinimalMarkdown from "@/components/chat/MinimalMarkdown";
import { RunStep } from "@/lib/timeline/components/RunStep";
import { STEP_ICONS } from "@/lib/timeline/icons";
import type {
  ToolQuestion,
  ToolQuestionAnswer,
} from "@/app/app/services/streamingModels";
import { fetchErrorDetail } from "@/lib/fetcher";
import { useNudgedCard, useToolQuestionAnswers } from "@/lib/chat/hooks";
import {
  connectTarget,
  type ToolQuestionCall,
  type ToolQuestionStatus,
} from "@/lib/chat/toolQuestions";
import ToolConnectCard from "@/lib/timeline/chat/message/messageComponents/ToolConnectCard";

interface ToolQuestionCardProps {
  question: ToolQuestionCall;
}

interface Choice {
  optionLabels: readonly string[];
  note: string;
}

const NO_CHOICE: Choice = { optionLabels: [], note: "" };

// The message of an MCP server's form shows its links as text and no
// images.
const FORM_MESSAGE = {
  a: ({ children }: { children?: React.ReactNode }) => <span>{children}</span>,
  img: () => null,
};

/** A timestamp as a local date-time control shows it: local time to the
 * minute, with no time zone. Text that is not a time gives "". */
function localDateTime(timestamp: string): string {
  const time = new Date(timestamp);
  return Number.isNaN(time.getTime())
    ? ""
    : new Date(time.getTime() - time.getTimezoneOffset() * 60_000)
        .toISOString()
        .slice(0, 16);
}

/** The choice that the card fills first: a question's default options, or
 * the default text of its field. */
function defaultChoice(question: ToolQuestion): Choice {
  const defaults = question.defaults ?? [];
  if (!question.input) return { optionLabels: defaults, note: "" };
  const note = defaults[0] ?? "";
  return {
    optionLabels: [],
    note: question.input.format === "date-time" ? localDateTime(note) : note,
  };
}

/** The native input type of a form field. */
function inputType(question: ToolQuestion): string {
  const input = question.input;
  if (!input || input.type !== "string") return "number";
  if (input.format === "email") return "email";
  if (input.format === "uri") return "url";
  if (input.format === "date") return "date";
  if (input.format === "date-time") return "datetime-local";
  return "text";
}

/** The card's answer to one question: its chosen options, a note, or both. */
function answerOf(question: ToolQuestion, choice: Choice): ToolQuestionAnswer {
  const note = choice.note.trim();
  const fallback = question.defaults?.[0];
  return {
    question_id: question.id,
    // A saved question can repeat a label; each label counts once.
    option_labels: [
      ...new Set(question.options.map((option) => option.label)),
    ].filter((label) => choice.optionLabels.includes(label)),
    // A field's text goes to the server as typed, a local time as a UTC
    // timestamp; a note goes to the agent. The control holds only minutes,
    // so an unchanged default goes back as the server sent it.
    ...(question.input
      ? {
          user_note: null,
          value:
            note && question.input.format === "date-time"
              ? fallback && note === localDateTime(fallback)
                ? fallback
                : new Date(note).toISOString()
              : note
                ? choice.note
                : null,
        }
      : { user_note: note || null }),
  };
}

/**
 * The agent's questions to the user. While they wait, the card shows one
 * question per page; each offers its options, in the model's order, and an
 * "Other" answer. A single-select question takes one option or the "Other"
 * answer; a multi-select question takes any of its options and the "Other"
 * answer together. Back and Next move between the pages and keep the choices;
 * the last page submits once every question has an answer. Once they end, a
 * record shows the answers.
 * A message that the user types in the chat also answers them; it shows as
 * the user's message after the record.
 * The form of an MCP server names the server and shows its Markdown message
 * above the questions. Its questions have no "Other" answer: a field
 * question takes typed text, a question that is not required can stay
 * empty, and Decline declines the form. Choosing the chosen option of a
 * single-select question that is not required again clears it.
 */
function ToolQuestionCard({ question }: ToolQuestionCardProps) {
  const { request, status } = question;
  const t = useTranslations("chat.messages.toolQuestion");
  const tCommon = useTranslations("common");
  const format = useFormatter();
  const {
    ref: cardRef,
    shaking,
    onAnimationEnd,
  } = useNudgedCard(request.question_request_id);
  const sendAnswers = useToolQuestionAnswers(request.question_request_id);
  const [choices, setChoices] = useState<ReadonlyMap<string, Choice>>(
    () =>
      new Map(request.questions.map((item) => [item.id, defaultChoice(item)]))
  );
  const form = request.elicitation ?? null;
  const [page, setPage] = useState(0);
  // Takes the focus after Back or Next, so screen readers read the new page.
  const pageRef = useRef<HTMLDivElement>(null);
  const pageTurned = useRef(false);
  const hintId = useId();
  const descriptionId = useId();
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const choiceOf = (item: ToolQuestion) => choices.get(item.id) ?? NO_CHOICE;
  const setChoice = (item: ToolQuestion, choice: Choice) =>
    setChoices((current) => new Map(current).set(item.id, choice));
  const total = request.questions.length;
  const isLastPage = page === total - 1;
  const unanswered = request.questions.flatMap((item, index) => {
    const { optionLabels, note } = choiceOf(item);
    return item.optional || optionLabels.length > 0 || note.trim() !== ""
      ? []
      : [index + 1];
  });
  const complete = unanswered.length === 0;

  async function submit(decline = false) {
    setSubmitting(true);
    setError(null);
    try {
      await sendAnswers(
        decline
          ? "decline"
          : request.questions.map((item) => answerOf(item, choiceOf(item)))
      );
    } catch (cause) {
      console.error("Failed to submit answers:", cause);
      setError(fetchErrorDetail(cause) ?? t("submitError"));
    } finally {
      setSubmitting(false);
    }
  }

  const headline = form
    ? t("elicitation.header", { server: form.server_name })
    : t("header", { count: total });
  const item = request.questions[page];
  const choice = item ? choiceOf(item) : NO_CHOICE;
  const footerHint =
    total > 1 && isLastPage && !complete
      ? t("page.unanswered", {
          count: unanswered.length,
          numbers: format.list(unanswered.map(String)),
        })
      : null;

  function turnTo(next: number) {
    pageTurned.current = true;
    setPage(next);
  }

  useEffect(() => {
    if (!pageTurned.current) return;
    pageTurned.current = false;
    pageRef.current?.focus();
  }, [page]);

  return (
    <div
      ref={cardRef}
      data-testid="tool-question-card"
      className={cn(shaking && "motion-safe:animate-shake")}
      onAnimationEnd={onAnimationEnd}
    >
      {status.kind !== "pending" ? (
        <QuestionRecord questions={request.questions} status={status} />
      ) : (
        <CometEdge active tone="info" speedSeconds={3.6}>
          <div className="rounded-08 overflow-hidden bg-background-neutral-00 p-4">
            <Section gap={4} alignItems="stretch" height="auto">
              <Section
                flexDirection="row"
                justifyContent="between"
                gap={4}
                height="auto"
              >
                <Section
                  flexDirection="row"
                  justifyContent="start"
                  gap={2}
                  width="fit"
                  height="auto"
                >
                  <SvgLoader className="size-4 shrink-0 stroke-status-info-05 motion-safe:animate-spin" />
                  <Text
                    as="p"
                    font="main-ui-muted"
                    color="text-04"
                    role="status"
                  >
                    {headline}
                  </Text>
                </Section>
                {total > 1 && (
                  <Text
                    as="p"
                    font="secondary-body"
                    color="text-03"
                    aria-live="polite"
                  >
                    {t("page.progress", { current: page + 1, total })}
                  </Text>
                )}
              </Section>
              {form && (
                <div data-testid="tool-question-form-message">
                  <MinimalMarkdown
                    content={form.message}
                    components={FORM_MESSAGE}
                  />
                </div>
              )}
              {item && (
                <div
                  ref={pageRef}
                  role="group"
                  aria-label={item.header}
                  tabIndex={-1}
                  className="outline-none"
                >
                  <Section gap={3} alignItems="stretch" height="auto">
                    {/* A form field shows its title, and its description
                        only when it says more. */}
                    <Content
                      font="main-ui-action"
                      title={item.question}
                      description={
                        !form
                          ? item.header
                          : item.description
                            ? richNodes(
                                <span id={descriptionId}>
                                  {item.description}
                                </span>
                              )
                            : undefined
                      }
                    />
                    {item.input ? (
                      <InputTypeIn
                        key={`${item.id}-input`}
                        type={inputType(item)}
                        value={choice.note}
                        aria-label={item.question}
                        aria-describedby={
                          item.description ? descriptionId : undefined
                        }
                        aria-required={!item.optional}
                        maxLength={item.input.max_length ?? undefined}
                        min={item.input.minimum ?? undefined}
                        max={item.input.maximum ?? undefined}
                        onChange={(event) =>
                          setChoice(item, {
                            optionLabels: [],
                            note: event.target.value,
                          })
                        }
                      />
                    ) : (
                      <QuestionOptions
                        key={item.id}
                        question={item}
                        selected={choice.optionLabels}
                        onSelect={(optionLabel) =>
                          setChoice(
                            item,
                            !item.multi_select
                              ? {
                                  optionLabels:
                                    item.optional &&
                                    choice.optionLabels.includes(optionLabel)
                                      ? []
                                      : [optionLabel],
                                  note: "",
                                }
                              : {
                                  ...choice,
                                  optionLabels: choice.optionLabels.includes(
                                    optionLabel
                                  )
                                    ? choice.optionLabels.filter(
                                        (label) => label !== optionLabel
                                      )
                                    : [...choice.optionLabels, optionLabel],
                                }
                          )
                        }
                      />
                    )}
                    {!form && (
                      <InputTypeIn
                        key={`${item.id}-note`}
                        value={choice.note}
                        placeholder={t("other.placeholder")}
                        aria-label={t("other.ariaLabel", {
                          header: item.header,
                        })}
                        onChange={(event) =>
                          setChoice(item, {
                            optionLabels: item.multi_select
                              ? choice.optionLabels
                              : [],
                            note: event.target.value,
                          })
                        }
                      />
                    )}
                  </Section>
                </div>
              )}
              {error && (
                <Text
                  as="p"
                  role="alert"
                  font="secondary-body"
                  color="status-error-05"
                >
                  {error}
                </Text>
              )}
              <Section
                flexDirection="row"
                justifyContent="between"
                gap={4}
                wrap
                height="auto"
              >
                <Text id={hintId} font="secondary-body" color="text-03">
                  {footerHint ?? ""}
                </Text>
                <Section
                  flexDirection="row"
                  justifyContent="end"
                  gap={2}
                  width="fit"
                  height="auto"
                >
                  {form && (
                    <Button
                      prominence="secondary"
                      size="sm"
                      disabled={submitting}
                      onClick={() => void submit(true)}
                    >
                      {t("elicitation.decline")}
                    </Button>
                  )}
                  {total > 1 && (
                    <Button
                      prominence="secondary"
                      size="sm"
                      disabled={page === 0}
                      onClick={() => turnTo(page - 1)}
                    >
                      {tCommon("backButton.label")}
                    </Button>
                  )}
                  {isLastPage ? (
                    <Button
                      key="submit"
                      prominence="primary"
                      size="sm"
                      disabled={!complete || submitting}
                      aria-describedby={footerHint ? hintId : undefined}
                      onClick={() => void submit()}
                    >
                      {t("submit")}
                    </Button>
                  ) : (
                    <Button
                      key="next"
                      prominence="primary"
                      size="sm"
                      onClick={() => turnTo(page + 1)}
                    >
                      {t("page.next")}
                    </Button>
                  )}
                </Section>
              </Section>
            </Section>
          </div>
        </CometEdge>
      )}
    </div>
  );
}

const OPTION_KEYS = new Set([
  "ArrowDown",
  "ArrowUp",
  "ArrowLeft",
  "ArrowRight",
  "Home",
  "End",
]);
const TOGGLE_KEYS = new Set([" ", "Enter"]);

interface QuestionOptionsProps {
  question: ToolQuestion;
  selected: readonly string[];
  onSelect: (optionLabel: string) => void;
}

/**
 * One question's options. A single-select question is a radio group: one
 * tab stop, on the chosen option or else the first; arrow keys, Home and
 * End move the choice, and Space or Enter chooses the focused option. A
 * multi-select question is a group of checkboxes, each a tab stop that
 * Space or Enter toggles, described by a hint above them.
 */
function QuestionOptions({
  question,
  selected,
  onSelect,
}: QuestionOptionsProps) {
  const t = useTranslations("chat.messages.toolQuestion");
  const hintId = useId();
  const refs = useRef<(HTMLDivElement | null)[]>([]);
  const { options, multi_select: multiSelect } = question;
  const current = options.findIndex((option) =>
    selected.includes(option.label)
  );
  function move(index: number, key: string) {
    const last = options.length - 1;
    const next =
      key === "Home"
        ? 0
        : key === "End"
          ? last
          : key === "ArrowDown" || key === "ArrowRight"
            ? index === last
              ? 0
              : index + 1
            : index === 0
              ? last
              : index - 1;
    const option = options[next];
    if (!option) return;
    if (!selected.includes(option.label)) onSelect(option.label);
    refs.current[next]?.focus();
  }
  return (
    <div
      role={multiSelect ? "group" : "radiogroup"}
      aria-label={question.question}
      aria-describedby={multiSelect ? hintId : undefined}
    >
      <Section gap={2} alignItems="stretch" height="auto">
        {multiSelect && (
          <Text id={hintId} as="p" font="secondary-body" color="text-03">
            {t("multiSelect.hint")}
          </Text>
        )}
        {options.map((option, index) => {
          const isSelected = selected.includes(option.label);
          return (
            <SelectCard
              key={`${index}-${option.label}`}
              ref={(element: HTMLElement | null) => {
                refs.current[index] =
                  element instanceof HTMLDivElement ? element : null;
              }}
              role={multiSelect ? "checkbox" : "radio"}
              aria-checked={isSelected}
              tabIndex={multiSelect || index === Math.max(current, 0) ? 0 : -1}
              state={isSelected ? "selected" : "empty"}
              padding={2}
              rounding={2}
              onClick={() => onSelect(option.label)}
              onKeyDown={(event) => {
                if (multiSelect && event.repeat && TOGGLE_KEYS.has(event.key)) {
                  event.preventDefault();
                  return;
                }
                if (multiSelect || !OPTION_KEYS.has(event.key)) return;
                event.preventDefault();
                move(index, event.key);
              }}
            >
              <Content
                font="main-ui-body"
                icon={
                  multiSelect
                    ? isSelected
                      ? SvgCheckSquare
                      : SvgSquare
                    : undefined
                }
                title={option.label}
                description={option.description || undefined}
              />
            </SelectCard>
          );
        })}
      </Section>
    </div>
  );
}

interface QuestionRecordProps {
  questions: ToolQuestion[];
  status: Exclude<ToolQuestionStatus, { kind: "pending" }>;
}

/**
 * How the questions ended, as a timeline step: its title counts the answered
 * questions, or else names the outcome, and its body pairs each question with
 * its answer. Questions that nobody answered show as a stopped step.
 */
function QuestionRecord({ questions, status }: QuestionRecordProps) {
  const t = useTranslations("chat.messages.toolQuestion");
  const format = useFormatter();
  const answers =
    status.kind === "answered" && status.answers ? status.answers : null;
  const lines = questions.map((item) => {
    const answer = answers?.find((entry) => entry.question_id === item.id);
    const option = answer?.option_labels.length
      ? format.list(answer.option_labels)
      : null;
    // A form field's answer is its value; a time shows in local time.
    const time =
      item.input?.format === "date-time" && answer?.value
        ? localDateTime(answer.value).replace("T", " ")
        : "";
    const note = answer?.user_note ?? (time || answer?.value) ?? null;
    return {
      id: item.id,
      question: item.question,
      answer:
        option && note
          ? t("record.optionAndNote", { option, note })
          : (option ?? note),
    };
  });
  const title = answers
    ? t("record.answeredCount", {
        count: lines.filter((line) => line.answer).length,
      })
    : status.kind === "answered"
      ? t("record.answeredInChat")
      : t(`record.${status.kind}`);
  return (
    <>
      <div role="status" className="sr-only">
        <Text as="p" font="main-ui-muted" color="text-04">
          {title}
        </Text>
      </div>
      <RunStep
        status={status.kind === "answered" ? "done" : "stopped"}
        icon={STEP_ICONS.request}
        title={title}
        body={
          <Section gap={3} alignItems="stretch" height="auto">
            {lines.map((line) => (
              <Section
                key={line.id}
                gap={0.5}
                alignItems="stretch"
                height="auto"
              >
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
        }
      />
    </>
  );
}

/** A question call's card: the connect card for a connect request, else the
 * agent's questions. A background agent's waiting card names the agent. */
function ToolRequestCard({ question }: ToolQuestionCardProps) {
  const t = useTranslations("chat.messages.toolQuestion");
  const target = connectTarget(question.request);
  const card = target ? (
    <ToolConnectCard question={question} target={target} />
  ) : (
    <ToolQuestionCard question={question} />
  );
  const agent = question.request.agent_name;
  if (!agent || question.status.kind !== "pending") return card;
  return (
    <Section gap={0.5} alignItems="stretch" height="auto">
      <Content
        font="secondary-body"
        titleColor="text-03"
        title={t("agentRequest", { agent })}
      />
      {card}
    </Section>
  );
}

// Callers rebuild question calls on every streamed packet; the request object
// and status stay the same until something changes.
export default memo(
  ToolRequestCard,
  (prev, next) =>
    prev.question.request === next.question.request &&
    prev.question.status === next.question.status
);
