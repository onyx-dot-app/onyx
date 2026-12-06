"use client";

import { useId, useRef, useState } from "react";
import { useFormatter, useTranslations } from "next-intl";
import {
  Button,
  InputCheckbox,
  InputSingleSelect,
  InputSwitch,
  InputTypeIn,
  Text,
} from "@opal/components";
import { InputHorizontal, InputVertical, Section } from "@opal/layouts";
import { cn } from "@opal/utils";
import { SvgLoader } from "@opal/icons";
import CometEdge from "@/refresh-components/CometEdge";
import IntegrationLink from "@/lib/timeline/chat/message/messageComponents/IntegrationLink";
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
  formContent,
  initialFormValues,
  linkHost,
  orderedFields,
  ownValue,
  type ToolQuestionCall,
  type ToolQuestionStatus,
} from "@/lib/chat/toolQuestions";

type FormValues = ElicitationFormValues;

const CHOICE_PREFIX = "choice:";
// The most digits a number format shows, so a value shows as it was sent.
const FULL_PRECISION = { maximumSignificantDigits: 21 } as const;

interface ToolElicitationCardProps {
  question: ToolQuestionCall;
  questions: ToolQuestion[];
}

/**
 * An MCP server asks the user for input during a tool call: a form to fill
 * in, or a link to open. The card names the server. Each link has its own
 * Open button, which shows its host; a link counts as accepted only once it
 * opened. Submit accepts the forms once every link opened; a request of links
 * alone is accepted when its last link opens. Decline says no, and Cancel
 * dismisses the request; each action answers every request of the card. The
 * response continues with the server's result.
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
  // The links that opened, by question ID.
  const [opened, setOpened] = useState<ReadonlySet<string>>(() => new Set());
  const [submitting, setSubmitting] = useState(false);
  // Why the last answer failed; an edit of the form clears it.
  const [error, setError] = useState<string | null>(null);
  const [blocked, setBlocked] = useState(false);
  const sending = useRef(false);

  const serverName = questions[0]?.elicitation?.server_name ?? "";
  const integrationId = questions[0]?.elicitation?.integration_id ?? null;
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
      const problem = fieldProblem(
        field,
        ownValue(form, name),
        required.has(name)
      );
      return problem ? [{ name, problem }] : [];
    });
  }
  const valid = questions.every((item) => problems(item).length === 0);
  const allOpened = links.every((item) => opened.has(item.id));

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
              ? formContent(
                  orderedFields(item.elicitation.request),
                  values.get(item.id) ?? {}
                )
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

  /** Opens one link in the click, so no popup blocker stops it. A blocked
   * popup does not count as opened. */
  function openLink(item: ToolQuestion) {
    const url = item.elicitation?.request.url;
    if (!url || !linkHost(url)) return;
    const opener = window.open("about:blank", "_blank");
    if (!opener) {
      setBlocked(true);
      return;
    }
    opener.opener = null;
    opener.location.href = url;
    setBlocked(false);
    const next = new Set(opened).add(item.id);
    setOpened(next);
    if (isLinkRequest && links.every((link) => next.has(link.id)))
      void answer(ELICITATION_ACCEPT_LABEL);
  }

  /** Accepts the forms, once every link opened. */
  function submit() {
    setTried(true);
    if (!valid || !allOpened) return;
    void answer(ELICITATION_ACCEPT_LABEL);
  }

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
              justifyContent="between"
              gap={2}
              wrap
              height="auto"
            >
              <Section
                flexDirection="row"
                justifyContent="start"
                gap={2}
                width="auto"
                height="auto"
              >
                <SvgLoader className="size-4 shrink-0 stroke-status-info-05 motion-safe:animate-spin" />
                <Text as="p" font="main-ui-muted" color="text-04" role="status">
                  {isLinkRequest
                    ? t("header.link", { server: serverName })
                    : t("header.form", { server: serverName })}
                </Text>
              </Section>
              {integrationId !== null && (
                <IntegrationLink
                  integrationId={integrationId}
                  name={serverName}
                />
              )}
            </Section>
            {questions.map((item) => (
              <ElicitationRequest
                key={item.id}
                question={item}
                values={values.get(item.id) ?? {}}
                problems={tried ? problems(item) : []}
                disabled={submitting}
                opened={opened.has(item.id)}
                onOpen={() => openLink(item)}
                onChange={(form) => {
                  setError(null);
                  setValues((current) => new Map(current).set(item.id, form));
                }}
              />
            ))}
            {!isLinkRequest && (
              <Text as="p" font="secondary-body" color="text-03">
                {t("form.noSecrets")}
              </Text>
            )}
            {!isLinkRequest && tried && !allOpened && (
              <Text as="p" font="secondary-body" color="status-error-05">
                {t("link.openFirst")}
              </Text>
            )}
            {[blocked ? t("link.blocked") : null, error].map(
              (message) =>
                message && (
                  <Text
                    key={message}
                    as="p"
                    role="alert"
                    font="secondary-body"
                    color="status-error-05"
                  >
                    {message}
                  </Text>
                )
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
              {/* A request of links alone sends itself when its last link
                  opens; Submit then stays to send it again after a failure. */}
              {(!isLinkRequest || allOpened) && (
                <Button
                  prominence="primary"
                  size="sm"
                  disabled={submitting}
                  onClick={submit}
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

interface FieldProblem {
  name: string;
  problem: NonNullable<ReturnType<typeof fieldProblem>>;
}

interface ElicitationRequestProps {
  question: ToolQuestion;
  values: FormValues;
  problems: FieldProblem[];
  disabled: boolean;
  opened: boolean;
  onOpen: () => void;
  onChange: (values: FormValues) => void;
}

/** One request of the server: its message, then its form or its link. */
function ElicitationRequest({
  question,
  values,
  problems,
  disabled,
  opened,
  onOpen,
  onChange,
}: ElicitationRequestProps) {
  const t = useTranslations("chat.messages.toolElicitation");
  const format = useFormatter();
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
          <Section
            flexDirection="row"
            justifyContent="end"
            width="full"
            height="auto"
          >
            <Button
              prominence={opened ? "secondary" : "primary"}
              size="sm"
              disabled={disabled || opened || !linkHost(request.url)}
              onClick={onOpen}
            >
              {opened
                ? t("link.opened")
                : t("actions.open", { host: linkHost(request.url) ?? "" })}
            </Button>
          </Section>
        </Section>
      ) : (
        orderedFields(request).map(([name, field]) => {
          const problem = problems.find((item) => item.name === name)?.problem;
          return (
            <ElicitationFieldInput
              key={name}
              name={name}
              field={field}
              value={ownValue(values, name)}
              optional={!required.has(name)}
              disabled={disabled}
              error={
                problem
                  ? "limit" in problem
                    ? t(`field.${problem.key}`, {
                        limit: format.number(problem.limit, FULL_PRECISION),
                      })
                    : t(`field.${problem.key}`)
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
        // The select reads "" as no choice, so each choice gets a prefix:
        // a server's "" stays a choice.
        <InputSingleSelect
          aria-label={title}
          placeholder={t("field.choose")}
          value={typeof value === "string" ? `${CHOICE_PREFIX}${value}` : ""}
          onValueChange={(picked) =>
            onChange(
              picked.startsWith(CHOICE_PREFIX)
                ? picked.slice(CHOICE_PREFIX.length)
                : null
            )
          }
          options={choices.map((choice) => ({
            ...choice,
            value: `${CHOICE_PREFIX}${choice.value}`,
          }))}
        />
      ) : field.type === "number" || field.type === "integer" ? (
        // The text as typed: the card never changes the user's number; a
        // number that the schema refuses shows an error instead.
        <InputTypeIn
          id={inputId}
          inputMode={field.type === "integer" ? "numeric" : "decimal"}
          value={typeof value === "string" ? value : ""}
          onChange={(event) => onChange(event.target.value)}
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
  const format = useFormatter();
  const server = questions[0]?.elicitation?.server_name ?? "";
  const answers =
    status.kind === "answered" && status.answers ? status.answers : null;
  const labelOf = (id: string) =>
    answers?.find((answer) => answer.question_id === id)?.option_labels[0] ??
    null;
  const label = answers?.[0]?.option_labels[0] ?? null;
  // An API client can answer each request with its own action.
  const mixed = new Set(answers?.map((a) => a.option_labels[0])).size > 1;
  const isLink = questions.every(
    (item) => item.elicitation?.request.mode === "url"
  );
  const actionName = (item: ToolQuestion): string | null => {
    const action = labelOf(item.id);
    if (action === ELICITATION_ACCEPT_LABEL)
      return item.elicitation?.request.mode === "url"
        ? t("link.opened")
        : t("actions.submit");
    if (action === ELICITATION_DECLINE_LABEL) return t("actions.decline");
    if (action === ELICITATION_CANCEL_LABEL) return t("actions.cancel");
    return null;
  };
  const title =
    status.kind === "answered" && !answers
      ? t("record.answeredInChat", { server })
      : mixed
        ? t("record.mixed", { server })
        : label === ELICITATION_ACCEPT_LABEL
          ? isLink
            ? t("record.opened", { server })
            : t("record.sent", { server })
          : label === ELICITATION_DECLINE_LABEL
            ? t("record.declined", { server })
            : label === ELICITATION_CANCEL_LABEL
              ? t("record.cancelled", { server })
              : t("record.notAnswered", { server });
  // The values sent, grouped by request: two requests can ask for the same
  // field name. Mixed actions show each request's action too.
  const groups = questions.flatMap((item) => {
    const request = item.elicitation?.request;
    const content = answers?.find(
      (answer) => answer.question_id === item.id
    )?.content;
    if (!request) return [];
    const action = mixed ? actionName(item) : null;
    const actionLine = action
      ? [{ key: "action", text: t("record.action", { action }) }]
      : [];
    const valueLines = orderedFields(request).flatMap(([name, field]) => {
      if (!content) return [];
      const value = ownValue(content, name);
      if (value === undefined || value === null) return [];
      const shown = Array.isArray(value)
        ? value.join(", ")
        : typeof value === "number"
          ? format.number(value, FULL_PRECISION)
          : String(value);
      const text = t("record.value", {
        field: field.title || name,
        value: shown,
      });
      return [{ key: `field:${name}`, text }];
    });
    const lines = [...actionLine, ...valueLines];
    if (lines.length === 0) return [];
    return [{ id: item.id, message: request.message || item.question, lines }];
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
          groups.length > 0 ? (
            <Section gap={2} alignItems="stretch" height="auto">
              {groups.map((group) => (
                <Section
                  key={group.id}
                  gap={1}
                  alignItems="stretch"
                  height="auto"
                >
                  {(groups.length > 1 || mixed) && (
                    <Text
                      as="p"
                      font="secondary-action"
                      color="text-04"
                      wordWrap="wrap-anywhere"
                    >
                      {group.message}
                    </Text>
                  )}
                  {group.lines.map((line) => (
                    <Text
                      key={line.key}
                      as="p"
                      font="secondary-body"
                      color="text-04"
                      wordWrap="wrap-anywhere"
                    >
                      {line.text}
                    </Text>
                  ))}
                </Section>
              ))}
            </Section>
          ) : undefined
        }
      />
    </>
  );
}
