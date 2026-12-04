"use client";

import { useId, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import {
  Button,
  InputCheckbox,
  InputNumber,
  InputSingleSelect,
  InputSwitch,
  InputTypeIn,
  Text,
} from "@opal/components";
import { InputHorizontal, InputVertical, Section } from "@opal/layouts";
import { cn } from "@opal/utils";
import { SvgLoader } from "@opal/icons";
import CometEdge from "@/refresh-components/CometEdge";
import { RunStep } from "@/lib/timeline/components/RunStep";
import { STEP_ICONS } from "@/lib/timeline/icons";
import type {
  ElicitationField,
  ElicitationFormValues,
  ElicitationValue,
  ToolQuestion,
} from "@/app/app/services/streamingModels";
import { fetchErrorDetail } from "@/lib/fetcher";
import { useNudgedCard, useToolQuestionAnswers } from "@/lib/chat/hooks";
import {
  ELICITATION_ACCEPT_LABEL,
  ELICITATION_CANCEL_LABEL,
  ELICITATION_DECLINE_LABEL,
  fieldChoices,
  fieldProblem,
  initialFormValues,
  linkHost,
  orderedFields,
  type ToolQuestionCall,
  type ToolQuestionStatus,
} from "@/lib/chat/toolQuestions";

type FormValues = ElicitationFormValues;

interface ToolElicitationCardProps {
  question: ToolQuestionCall;
  questions: ToolQuestion[];
}

/**
 * An MCP server asks the user for input during a tool call: a form to fill
 * in, or a link to open. The card names the server. Submit (or Open for a
 * link) accepts, Decline says no, and Cancel dismisses the request; each
 * action answers every request of the card. A link opens only after the
 * user clicks Open, which shows its host. The response continues with the
 * server's result.
 */
export default function ToolElicitationCard({
  question,
  questions,
}: ToolElicitationCardProps) {
  const { request } = question;
  const t = useTranslations("chat.messages.toolElicitation");
  const tQuestion = useTranslations("chat.messages.toolQuestion");
  const {
    ref: cardRef,
    shaking,
    onAnimationEnd,
  } = useNudgedCard(request.question_request_id);
  const sendAnswers = useToolQuestionAnswers(request.question_request_id);
  const [values, setValues] = useState<ReadonlyMap<string, FormValues>>(
    () =>
      new Map(
        questions.flatMap((item) => {
          const schema = item.elicitation?.request.requested_schema;
          return schema ? [[item.id, initialFormValues(schema)]] : [];
        })
      )
  );
  // Field problems show once the user tried to submit.
  const [tried, setTried] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const sending = useRef(false);

  const serverName = questions[0]?.elicitation?.server_name ?? "";
  const links = questions.flatMap((item) =>
    item.elicitation?.request.mode === "url" ? [item] : []
  );
  const isLinkRequest = links.length === questions.length;

  function problems(item: ToolQuestion) {
    const schema = item.elicitation?.request.requested_schema;
    if (!schema) return [];
    const form = values.get(item.id) ?? {};
    const required = new Set(schema.required ?? []);
    const request = item.elicitation?.request;
    return (request ? orderedFields(request) : []).flatMap(([name, field]) => {
      const problem = fieldProblem(field, form[name], required.has(name));
      return problem ? [{ name, problem }] : [];
    });
  }
  const valid = questions.every((item) => problems(item).length === 0);

  async function answer(label: string) {
    if (sending.current) return;
    const accepted = label === ELICITATION_ACCEPT_LABEL;
    sending.current = true;
    setSubmitting(true);
    setError(null);
    try {
      await sendAnswers(
        questions.map((item) => ({
          question_id: item.id,
          option_labels: [label],
          user_note: null,
          content:
            accepted && item.elicitation?.request.mode === "form"
              ? withoutEmpty(values.get(item.id) ?? {})
              : null,
        }))
      );
    } catch (cause) {
      console.error("Failed to answer the server's request:", cause);
      setError(fetchErrorDetail(cause) ?? tQuestion("submitError"));
    } finally {
      sending.current = false;
      setSubmitting(false);
    }
  }

  /** Accepts every request: opens each link, then sends the answers. */
  function accept() {
    if (!isLinkRequest && !valid) {
      setTried(true);
      return;
    }
    // Open inside the click, before any await, so no popup blocker stops it.
    for (const item of links) {
      const url = item.elicitation?.request.url;
      if (url && linkHost(url))
        window.open(url, "_blank", "noopener,noreferrer");
    }
    void answer(ELICITATION_ACCEPT_LABEL);
  }

  const hosts = links.flatMap((item) => {
    const host = linkHost(item.elicitation?.request.url);
    return host ? [host] : [];
  });

  return (
    <div
      ref={cardRef}
      data-testid="tool-elicitation-card"
      className={cn(shaking && "motion-safe:animate-shake")}
      onAnimationEnd={onAnimationEnd}
    >
      <CometEdge active tone="info" speedSeconds={3.6}>
        <div className="rounded-08 border border-status-info-03 overflow-hidden bg-background-neutral-00 p-4">
          <Section gap={4} alignItems="stretch" height="auto">
            <Section
              flexDirection="row"
              justifyContent="start"
              gap={2}
              height="auto"
            >
              <SvgLoader className="size-4 shrink-0 stroke-status-info-05 motion-safe:animate-spin" />
              <Text as="p" font="main-ui-muted" color="text-04" role="status">
                {isLinkRequest
                  ? t("header.link", { server: serverName })
                  : t("header.form", { server: serverName })}
              </Text>
            </Section>
            {questions.map((item) => (
              <ElicitationRequest
                key={item.id}
                question={item}
                values={values.get(item.id) ?? {}}
                problems={tried ? problems(item) : []}
                disabled={submitting}
                onChange={(form) =>
                  setValues((current) => new Map(current).set(item.id, form))
                }
              />
            ))}
            {!isLinkRequest && (
              <Text as="p" font="secondary-body" color="text-03">
                {t("form.noSecrets")}
              </Text>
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
              justifyContent="end"
              gap={2}
              wrap
              height="auto"
            >
              <Button
                prominence="tertiary"
                size="sm"
                disabled={submitting}
                onClick={() => void answer(ELICITATION_CANCEL_LABEL)}
              >
                {t("actions.cancel")}
              </Button>
              <Button
                prominence="secondary"
                size="sm"
                disabled={submitting}
                onClick={() => void answer(ELICITATION_DECLINE_LABEL)}
              >
                {t("actions.decline")}
              </Button>
              {isLinkRequest ? (
                <Button
                  prominence="primary"
                  size="sm"
                  disabled={submitting || hosts.length !== links.length}
                  onClick={accept}
                >
                  {t("actions.open", { host: hosts.join(", ") })}
                </Button>
              ) : (
                <Button
                  prominence="primary"
                  size="sm"
                  disabled={submitting}
                  onClick={accept}
                >
                  {t("actions.submit")}
                </Button>
              )}
            </Section>
          </Section>
        </div>
      </CometEdge>
    </div>
  );
}

/** The values to send: an empty optional field is left out. */
function withoutEmpty(form: FormValues): FormValues {
  return Object.fromEntries(
    Object.entries(form).filter(
      ([, value]) =>
        value !== null &&
        value !== "" &&
        !(Array.isArray(value) && value.length === 0)
    )
  );
}

interface FieldProblem {
  name: string;
  problem: NonNullable<ReturnType<typeof fieldProblem>>;
}

interface ElicitationRequestProps {
  question: ToolQuestion;
  values: FormValues;
  problems: FieldProblem[];
  disabled: boolean;
  onChange: (values: FormValues) => void;
}

/** One request of the server: its message, then its form or its link. */
function ElicitationRequest({
  question,
  values,
  problems,
  disabled,
  onChange,
}: ElicitationRequestProps) {
  const t = useTranslations("chat.messages.toolElicitation");
  const request = question.elicitation?.request;
  if (!request) return null;
  const schema = request.requested_schema;
  const required = new Set(schema?.required ?? []);
  return (
    <Section gap={3} alignItems="stretch" height="auto">
      <Text
        as="p"
        font="main-ui-action"
        color="text-05"
        wordWrap="wrap-anywhere"
      >
        {request.message || question.question}
      </Text>
      {request.mode === "url" ? (
        <Section gap={1} alignItems="stretch" height="auto">
          <Text as="p" font="secondary-body" color="text-03">
            {t("link.destination")}
          </Text>
          <Text
            as="p"
            font="secondary-mono"
            color="text-04"
            wordWrap="wrap-anywhere"
          >
            {request.url ?? ""}
          </Text>
        </Section>
      ) : (
        orderedFields(request).map(([name, field]) => {
          const problem = problems.find((item) => item.name === name)?.problem;
          return (
            <ElicitationFieldInput
              key={name}
              name={name}
              field={field}
              value={values[name]}
              optional={!required.has(name)}
              disabled={disabled}
              error={
                problem
                  ? problem.key === "required"
                    ? t("field.required")
                    : t(`field.${problem.key}`, { limit: problem.limit })
                  : undefined
              }
              onChange={(value) => onChange({ ...values, [name]: value })}
            />
          );
        })
      )}
    </Section>
  );
}

interface ElicitationFieldInputProps {
  name: string;
  field: ElicitationField;
  value: ElicitationValue | undefined;
  optional: boolean;
  disabled: boolean;
  error: string | undefined;
  onChange: (value: ElicitationValue) => void;
}

/** One form field, as the input that fits its type. */
function ElicitationFieldInput({
  name,
  field,
  value,
  optional,
  disabled,
  error,
  onChange,
}: ElicitationFieldInputProps) {
  const t = useTranslations("chat.messages.toolElicitation");
  const inputId = useId();
  const title = field.title || name;
  const choices = fieldChoices(field);
  const suffix = optional ? "optional" : undefined;

  if (field.type === "boolean") {
    return (
      <InputHorizontal
        title={title}
        description={field.description}
        withLabel
        disabled={disabled}
      >
        <InputSwitch
          aria-label={title}
          checked={value === true}
          onCheckedChange={(checked) => onChange(checked)}
        />
      </InputHorizontal>
    );
  }
  if (field.type === "array") {
    const chosen = Array.isArray(value) ? value : [];
    return (
      <InputVertical
        title={title}
        description={field.description}
        suffix={suffix}
        error={error}
      >
        <Section gap={1} alignItems="stretch" height="auto">
          {choices.map((choice) => (
            <InputHorizontal
              key={choice.value}
              title={choice.title}
              withLabel
              disabled={disabled}
            >
              <InputCheckbox
                aria-label={choice.title}
                checked={chosen.includes(choice.value)}
                onCheckedChange={(checked) =>
                  onChange(
                    checked
                      ? [...chosen, choice.value]
                      : chosen.filter((item) => item !== choice.value)
                  )
                }
              />
            </InputHorizontal>
          ))}
        </Section>
      </InputVertical>
    );
  }
  return (
    <InputVertical
      title={title}
      description={field.description}
      suffix={suffix}
      disabled={disabled}
      error={error}
      withLabel={inputId}
    >
      {choices.length > 0 ? (
        <InputSingleSelect
          aria-label={title}
          placeholder={t("field.choose")}
          value={typeof value === "string" ? value : ""}
          onValueChange={(picked) => onChange(picked || null)}
          options={choices}
        />
      ) : field.type === "number" || field.type === "integer" ? (
        <InputNumber
          id={inputId}
          value={typeof value === "number" ? value : null}
          onChange={(number) => onChange(number)}
          min={field.minimum}
          max={field.maximum}
          decimalPlaces={field.type === "integer" ? 0 : 6}
          plain
        />
      ) : (
        <InputTypeIn
          id={inputId}
          value={typeof value === "string" ? value : ""}
          placeholder={
            field.format === "date"
              ? t("field.datePlaceholder")
              : field.format === "date-time"
                ? t("field.dateTimePlaceholder")
                : undefined
          }
          onChange={(event) => onChange(event.target.value)}
        />
      )}
    </InputVertical>
  );
}

interface ElicitationRecordProps {
  questions: ToolQuestion[];
  status: Exclude<ToolQuestionStatus, { kind: "pending" }>;
}

/**
 * How the server's request ended, as a timeline step: its title says what
 * the user did, and an accepted form lists the values sent.
 */
export function ElicitationRecord({
  questions,
  status,
}: ElicitationRecordProps) {
  const t = useTranslations("chat.messages.toolElicitation");
  const server = questions[0]?.elicitation?.server_name ?? "";
  const answers =
    status.kind === "answered" && status.answers ? status.answers : null;
  const label = answers?.[0]?.option_labels[0] ?? null;
  const isLink = questions.every(
    (item) => item.elicitation?.request.mode === "url"
  );
  const title =
    status.kind === "answered" && !answers
      ? t("record.answeredInChat", { server })
      : label === ELICITATION_ACCEPT_LABEL
        ? isLink
          ? t("record.opened", { server })
          : t("record.sent", { server })
        : label === ELICITATION_DECLINE_LABEL
          ? t("record.declined", { server })
          : label === ELICITATION_CANCEL_LABEL
            ? t("record.cancelled", { server })
            : t("record.notAnswered", { server });
  const lines = questions.flatMap((item) => {
    const request = item.elicitation?.request;
    const content = answers?.find(
      (answer) => answer.question_id === item.id
    )?.content;
    if (!request || !content) return [];
    return orderedFields(request).flatMap(([name, field]) => {
      const value = content[name];
      if (value === undefined || value === null) return [];
      const shown = Array.isArray(value) ? value.join(", ") : String(value);
      return [{ name, title: field.title || name, value: shown }];
    });
  });
  return (
    <>
      <div role="status" className="sr-only">
        <Text as="p" font="main-ui-muted" color="text-04">
          {title}
        </Text>
      </div>
      <RunStep
        status="done"
        icon={STEP_ICONS.request}
        title={title}
        body={
          lines.length > 0 ? (
            <Section gap={1} alignItems="stretch" height="auto">
              {lines.map((line) => (
                <Text
                  key={line.name}
                  as="p"
                  font="secondary-body"
                  color="text-04"
                  wordWrap="wrap-anywhere"
                >
                  {t("record.value", { field: line.title, value: line.value })}
                </Text>
              ))}
            </Section>
          ) : undefined
        }
      />
    </>
  );
}
