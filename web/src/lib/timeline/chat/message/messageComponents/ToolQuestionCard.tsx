"use client";

// Adapted from T3 Code (MIT, github.com/pingdotgg/t3code).
import { memo, useEffect, useId, useRef, useState } from "react";
import { useFormatter, useTranslations } from "next-intl";
import {
  Button,
  InputTypeIn,
  SelectCard,
  Text,
  CometEdge,
} from "@opal/components";
import { Content, Section } from "@opal/layouts";
import { cn } from "@opal/utils";
import { SvgCheckSquare, SvgLoader, SvgSquare } from "@opal/icons";
import MinimalMarkdown from "@/components/chat/MinimalMarkdown";
import { stripBidiControls } from "@onyx-ai/shared/utils";
import type {
  ToolQuestion,
  ToolQuestionRequest,
} from "@/app/app/services/streamingModels";
import type { ToolQuestionAnswer } from "@onyx-ai/shared/api";
import { fetchErrorDetail } from "@/lib/fetcher";
import { useNudgedCard, useToolQuestionAnswers } from "@/lib/chat/hooks";
import { useToolRequestUi } from "@/lib/chat/toolApprovals";
import { connectTarget, localDateTime } from "@/lib/chat/toolQuestions";
import ToolConnectCard from "@/lib/timeline/chat/message/messageComponents/ToolConnectCard";

interface ToolQuestionCardProps {
  request: ToolQuestionRequest;
}

interface ToolRequestCardProps extends ToolQuestionCardProps {
  /** Who asks, when not the chat's own agent: the answer's model of a
   * multi-model turn. A background subagent's request names its agent. */
  requester?: string;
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

/** Whether a field's local date-time names a time that the time zone skips,
 * such as 02:30 on the night that the clocks go forward: its timestamp would
 * name another time. */
function skipsLocalTime(question: ToolQuestion, note: string): boolean {
  return (
    question.input?.format === "date-time" &&
    note !== "" &&
    localDateTime(note) !== note.slice(0, 16)
  );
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
 * the last page submits once every question has an answer. The question
 * call's step shows the answers.
 * A message that the user types in the chat also answers them; it shows as
 * the user's message after that step.
 * The form of an MCP server names the server and shows its Markdown message
 * above the questions. Its questions have no "Other" answer: a field
 * question takes typed text, a question that is not required can stay
 * empty, and Decline declines the form. Choosing the chosen option of a
 * single-select question that is not required again clears it.
 */
function ToolQuestionCard({ request }: ToolQuestionCardProps) {
  const t = useTranslations("chat.messages.toolQuestion");
  const tCommon = useTranslations("common");
  const format = useFormatter();
  const {
    ref: cardRef,
    shaking,
    onAnimationEnd,
  } = useNudgedCard(request.question_request_id);
  const sendAnswers = useToolQuestionAnswers(request.question_request_id);
  // The answers the user left when the dock showed another request.
  const [draft] = useState(() =>
    useToolRequestUi.getState().questionDrafts.get(request.question_request_id)
  );
  const [choices, setChoices] = useState<ReadonlyMap<string, Choice>>(
    () =>
      draft?.choices ??
      new Map(request.questions.map((item) => [item.id, defaultChoice(item)]))
  );
  const form = request.elicitation ?? null;
  const [page, setPage] = useState(draft?.page ?? 0);
  // A card that the user only looks at saves no draft.
  const mounting = useRef(true);
  useEffect(() => {
    if (mounting.current) {
      mounting.current = false;
      return;
    }
    useToolRequestUi
      .getState()
      .saveQuestionDraft(request.question_request_id, { choices, page });
  }, [choices, page]);
  // Takes the focus after Back or Next, so screen readers read the new page.
  const pageRef = useRef<HTMLDivElement>(null);
  const pageTurned = useRef(false);
  const hintId = useId();
  const descriptionId = useId();
  // In the store, not the card: the dock swaps the card out and back, and a
  // send that is still running must keep Submit off and show its error.
  const submitting = useToolRequestUi((state) =>
    state.submittingQuestions.has(request.question_request_id)
  );
  const setSubmitting = (value: boolean) =>
    useToolRequestUi
      .getState()
      .setQuestionSubmitting(request.question_request_id, value);
  const error = useToolRequestUi(
    (state) => state.questionErrors.get(request.question_request_id) ?? null
  );
  const setError = (value: string | null) =>
    useToolRequestUi
      .getState()
      .setQuestionError(request.question_request_id, value);

  const choiceOf = (item: ToolQuestion) => choices.get(item.id) ?? NO_CHOICE;
  const setChoice = (item: ToolQuestion, choice: Choice) =>
    setChoices((current) => new Map(current).set(item.id, choice));
  const total = request.questions.length;
  const isLastPage = page === total - 1;
  const unanswered = request.questions.flatMap((item, index) => {
    const { optionLabels, note } = choiceOf(item);
    return skipsLocalTime(item, note) ||
      (!item.optional && optionLabels.length === 0 && note.trim() === "")
      ? [index + 1]
      : [];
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

  const item = request.questions[page];
  const choice = item ? choiceOf(item) : NO_CHOICE;
  const skippedTime = item ? skipsLocalTime(item, choice.note) : false;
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
      <CometEdge>
        {/* The comet draws on this box, around the scrolling one. */}
        <div className="rounded-08">
          <div className="rounded-08 max-h-[45dvh] overflow-y-auto bg-background-neutral-00 p-4">
            <Section gap={4} alignItems="stretch" height="auto">
              {form && (
                <Section gap={1} alignItems="stretch" height="auto">
                  <Text as="p" font="secondary-body" color="text-03">
                    {t("elicitation.header", {
                      server: stripBidiControls(form.server_name),
                    })}
                  </Text>
                  <div data-testid="tool-question-form-message">
                    <MinimalMarkdown
                      content={form.message}
                      components={FORM_MESSAGE}
                    />
                  </div>
                </Section>
              )}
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
                  <div
                    data-request-title=""
                    tabIndex={-1}
                    className="min-w-0 outline-none"
                  >
                    <Text
                      as="p"
                      font="main-ui-action"
                      color="text-05"
                      wordWrap="wrap-anywhere"
                    >
                      {item?.question}
                    </Text>
                    {/* A form field shows its description only when it says
                      more than its title. */}
                    {form && item?.description && (
                      <Text
                        as="p"
                        id={descriptionId}
                        font="secondary-body"
                        color="text-03"
                        wordWrap="wrap-anywhere"
                      >
                        {item.description}
                      </Text>
                    )}
                  </div>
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
              {item && (
                <div
                  ref={pageRef}
                  role="group"
                  aria-label={item.header}
                  tabIndex={-1}
                  className="outline-none"
                >
                  <Section gap={3} alignItems="stretch" height="auto">
                    {item.input ? (
                      <InputTypeIn
                        key={`${item.id}-input`}
                        type={inputType(item)}
                        variant={skippedTime ? "error" : "primary"}
                        value={choice.note}
                        aria-label={item.question}
                        aria-describedby={
                          form && item.description ? descriptionId : undefined
                        }
                        aria-required={!item.optional}
                        aria-invalid={skippedTime}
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
                    {skippedTime && (
                      <Text
                        as="p"
                        role="alert"
                        font="secondary-body"
                        color="status-error-05"
                      >
                        {t("elicitation.skippedTime")}
                      </Text>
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
        </div>
      </CometEdge>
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
    // A key that lands on the chosen option keeps it; only a click on it
    // clears an optional choice.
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

/** A question call's card: the connect card for a connect request, else the
 * agent's questions. A background subagent's card names the subagent. */
function ToolRequestCard({ request, requester }: ToolRequestCardProps) {
  const t = useTranslations("chat.messages.toolQuestion");
  const target = connectTarget(request);
  const agent = request.agent_name;
  if (target)
    return (
      <ToolConnectCard
        request={request}
        target={target}
        requester={agent ?? requester}
      />
    );
  if (!agent) return <ToolQuestionCard request={request} />;
  return (
    <Section gap={0.5} alignItems="stretch" height="auto">
      <Content
        font="secondary-body"
        titleColor="text-03"
        title={t("agentRequest", { agent: stripBidiControls(agent) })}
      />
      <ToolQuestionCard request={request} />
    </Section>
  );
}

// Callers rebuild requests on every streamed packet; the request object stays
// the same until something changes.
export default memo(
  ToolRequestCard,
  (prev, next) =>
    prev.request === next.request && prev.requester === next.requester
);
