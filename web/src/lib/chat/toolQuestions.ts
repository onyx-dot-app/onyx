/**
 * The questions that the agent asks the user: how one response's packets
 * show them and how a question call shows.
 */
import {
  ConnectTarget,
  ElicitationField,
  ElicitationFormValues,
  ElicitationSchema,
  ElicitationValue,
  MCPElicitation,
  Packet,
  PacketType,
  ToolQuestion,
  ToolQuestionAnswer,
  ToolQuestionRequest,
  ToolQuestionResolved,
} from "@/app/app/services/streamingModels";
import { type CachedRead, readOnce } from "@/lib/chat/packetReads";

/** What one response's packets say about a question call. */
export interface ToolQuestionEntry {
  turnIndex: number;
  request: ToolQuestionRequest;
  /** Null until the resolution packet arrives. */
  resolution: ToolQuestionResolved | null;
}

export interface ToolQuestionRead {
  entries: ToolQuestionEntry[];
}

const questionReads = new WeakMap<Packet[], CachedRead<ToolQuestionRead>>();
const QUESTION_PACKETS: ReadonlySet<string> = new Set([
  PacketType.TOOL_QUESTION_REQUEST,
  PacketType.TOOL_QUESTION_RESOLVED,
]);
const QUESTION_OUTCOMES: ReadonlySet<string> = new Set<
  ToolQuestionResolved["outcome"]
>(["answered", "cancelled"]);

/**
 * The question calls in one response's packets and how they ended. As with
 * approvals, only the resolution packet ends a question; a stop does not.
 */
export function readToolQuestions(packets: Packet[]): ToolQuestionRead {
  return readOnce(questionReads, packets, QUESTION_PACKETS, (packets) => {
    const entries = new Map<string, ToolQuestionEntry>();
    const resolutions = new Map<string, ToolQuestionResolved>();
    for (const packet of packets) {
      if (packet.obj.type === PacketType.TOOL_QUESTION_REQUEST) {
        entries.set(packet.obj.question_request_id, {
          turnIndex: packet.placement.turn_index,
          request: packet.obj,
          resolution: null,
        });
      } else if (
        packet.obj.type === PacketType.TOOL_QUESTION_RESOLVED &&
        QUESTION_OUTCOMES.has(packet.obj.outcome)
      ) {
        resolutions.set(packet.obj.question_request_id, packet.obj);
      }
    }
    return {
      entries: Array.from(entries.values(), (entry) => ({
        ...entry,
        resolution: resolutions.get(entry.request.question_request_id) ?? null,
      })),
    };
  });
}

// The labels of a connect request's two answers. Mirrors
// `backend/onyx/chat/tool_questions.py`.
export const CONNECT_QUESTION_ID = "connect";
export const CONNECTED_LABEL = "Connect";
export const NOT_CONNECTED_LABEL = "Not now";

/** The integration that a connect request asks the user to connect, or null
 * for the agent's own questions. */
export function connectTarget(
  request: ToolQuestionRequest
): ConnectTarget | null {
  return request.questions.length === 1
    ? (request.questions[0]?.connect ?? null)
    : null;
}

// The labels of an MCP elicitation's three actions. Mirrors
// `backend/onyx/tools/tool_implementations/mcp/elicitation.py`.
export const ELICITATION_ACCEPT_LABEL = "Accept";
export const ELICITATION_DECLINE_LABEL = "Decline";
export const ELICITATION_CANCEL_LABEL = "Cancel";

/** The questions of an MCP server's elicitation request, or null for any
 * other request. */
export function elicitationQuestions(
  request: ToolQuestionRequest
): ToolQuestion[] | null {
  return request.questions.length > 0 &&
    request.questions.every((question) => question.elicitation)
    ? request.questions
    : null;
}

/** A form's fields in the server's order: the saved order, then any field
 * that it does not name. */
export function orderedFields(
  request: MCPElicitation
): [string, ElicitationField][] {
  const properties = request.requested_schema?.properties ?? {};
  const order = request.field_order ?? [];
  const names = [
    ...order.filter((name) => name in properties),
    ...Object.keys(properties).filter((name) => !order.includes(name)),
  ];
  return names.flatMap((name) => {
    const field = properties[name];
    if (!field) return [];
    const entry: [string, ElicitationField] = [name, field];
    return [entry];
  });
}

/** The values a form starts with: each field's default, when the server
 * gives one of the field's type. */
export function initialFormValues(
  schema: ElicitationSchema
): ElicitationFormValues {
  const values: ElicitationFormValues = {};
  for (const [name, field] of Object.entries(schema.properties)) {
    const value = field.default;
    if (
      (field.type === "string" && typeof value === "string") ||
      ((field.type === "number" || field.type === "integer") &&
        typeof value === "number") ||
      (field.type === "boolean" && typeof value === "boolean") ||
      (field.type === "array" &&
        Array.isArray(value) &&
        value.every((item) => typeof item === "string"))
    ) {
      values[name] = value;
    } else if (field.type === "boolean") {
      values[name] = false;
    }
  }
  return values;
}

/** The choices of an enum field or a multi-select field, as value and title. */
export function fieldChoices(
  field: ElicitationField
): { value: string; title: string }[] {
  const source = field.type === "array" ? field.items : field;
  if (!source) return [];
  const titled = "oneOf" in source ? source.oneOf : undefined;
  const anyOf = "anyOf" in source ? source.anyOf : undefined;
  const options = titled ?? anyOf;
  if (options)
    return options.map((option) => ({
      value: option.const,
      title: option.title ?? option.const,
    }));
  const names = "enumNames" in source ? source.enumNames : undefined;
  return (source.enum ?? []).map((value, index) => ({
    value,
    title: names?.[index] ?? value,
  }));
}

/** Why a field's value is not valid, as a message key and its arguments, or
 * null. The server checks the whole schema again. */
export function fieldProblem(
  field: ElicitationField,
  value: ElicitationValue | undefined,
  required: boolean
):
  | { key: "required" }
  | { key: "min" | "max" | "minLength" | "maxLength"; limit: number }
  | null {
  const empty =
    value === undefined ||
    value === null ||
    value === "" ||
    (Array.isArray(value) && value.length === 0);
  if (empty) return required ? { key: "required" } : null;
  if (typeof value === "number") {
    if (field.minimum !== undefined && value < field.minimum)
      return { key: "min", limit: field.minimum };
    if (field.maximum !== undefined && value > field.maximum)
      return { key: "max", limit: field.maximum };
  }
  if (typeof value === "string") {
    if (field.minLength !== undefined && value.length < field.minLength)
      return { key: "minLength", limit: field.minLength };
    if (field.maxLength !== undefined && value.length > field.maxLength)
      return { key: "maxLength", limit: field.maxLength };
  }
  return null;
}

/** The host of a link that a server asks the user to open, or null for a
 * link that is not web. */
export function linkHost(url: string | null | undefined): string | null {
  try {
    const parsed = new URL(url ?? "");
    return parsed.protocol === "https:" || parsed.protocol === "http:"
      ? parsed.host
      : null;
  } catch {
    return null;
  }
}

/** Whether a connect request's answers say that the user connected. */
export function saysConnected(
  answers: readonly ToolQuestionAnswer[] | null | undefined
): boolean {
  return (answers ?? []).some((answer) =>
    answer.option_labels.includes(CONNECTED_LABEL)
  );
}

/**
 * How a question call shows. "closed": nothing waits for an answer any more,
 * and this client does not know how it ended.
 */
export type ToolQuestionStatus =
  | { kind: "pending" }
  | { kind: "closed" }
  | { kind: "cancelled" }
  | {
      kind: "answered";
      /** The card's answers, in the order of the questions. */
      answers: ToolQuestionAnswer[] | null;
      /** The text that the user typed in the chat instead of the card. */
      message: string | null;
    };

export const PENDING_QUESTION: ToolQuestionStatus = { kind: "pending" };
const CANCELLED_QUESTION: ToolQuestionStatus = { kind: "cancelled" };

/** A question call, as the card or its record shows it. */
export interface ToolQuestionCall {
  turnIndex: number;
  request: ToolQuestionRequest;
  status: ToolQuestionStatus;
}

/**
 * As with approvals, the resolution packet decides the status. Before it
 * arrives, an answer this client sent decides it.
 */
export function toolQuestionStatus(
  entry: ToolQuestionEntry,
  localStatus: ToolQuestionStatus | undefined
): ToolQuestionStatus {
  const { resolution } = entry;
  if (resolution === null) return localStatus ?? PENDING_QUESTION;
  if (resolution.outcome === "cancelled") return CANCELLED_QUESTION;
  return {
    kind: "answered",
    answers: resolution.answers ?? null,
    message: resolution.message ?? null,
  };
}
