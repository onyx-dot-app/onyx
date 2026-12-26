import {
  SvgAlertCircle,
  SvgClock,
  SvgLock,
  SvgServer,
  SvgUnplug,
} from "@opal/icons";
import type { IconFunctionComponent } from "@opal/types";

/** The icon of an error card, by the error's code. */
export function getErrorIcon(errorCode?: string): IconFunctionComponent {
  switch (errorCode) {
    case "RATE_LIMIT":
    case "RATE_LIMITED":
      return SvgClock;
    case "AUTH_ERROR":
    case "PERMISSION_DENIED":
      return SvgLock;
    case "CONNECTION_ERROR":
      return SvgUnplug;
    case "SERVICE_UNAVAILABLE":
      return SvgServer;
    default:
      return SvgAlertCircle;
  }
}

const ERROR_TITLE_CODES = [
  "RATE_LIMIT",
  "RATE_LIMITED",
  "AUTH_ERROR",
  "PERMISSION_DENIED",
  "CONTEXT_TOO_LONG",
  "TOOL_CALL_FAILED",
  "CONNECTION_ERROR",
  "SERVICE_UNAVAILABLE",
  "INIT_FAILED",
  "VALIDATION_ERROR",
  "BUDGET_EXCEEDED",
  "MODEL_REFUSAL",
  "CONTENT_POLICY",
  "BAD_REQUEST",
  "NOT_FOUND",
  "API_ERROR",
  "RESPONSE_SAVE_ERROR",
  "STREAM_GAP",
  "CHAT_STARTUP_ERROR",
  "AGENT_EXECUTION_FAILED",
] as const;

export type ErrorTitleCode = (typeof ERROR_TITLE_CODES)[number];

export type ErrorTitles = Record<ErrorTitleCode | "default", string>;

function isErrorTitleCode(value: string): value is ErrorTitleCode {
  // SAFETY: the cast only widens the argument for the readonly-array
  // `includes` signature; membership is still checked at runtime.
  return ERROR_TITLE_CODES.includes(value as ErrorTitleCode);
}

/**
 * Get a human-readable title for a given error code. The caller supplies the
 * titles because only a component can translate them.
 */
export const getErrorTitle = (
  errorCode: string | undefined,
  titles: ErrorTitles
): string =>
  errorCode && isErrorTitleCode(errorCode) ? titles[errorCode] : titles.default;
