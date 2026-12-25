import type { PlaceholderCheck } from "@/lib/richInputMarks";
import type { PickerPlaceholder } from "@/lib/skills/picker";
import { USER_PLACEHOLDERS } from "@/lib/agents/userPlaceholders";

/** The tokens that the backend fills in a system prompt and in agent and
 * project instructions, as typed: `onyx/prompts/chat_prompts.py`
 * `*_REPLACEMENT_PAT`. */
const SYSTEM_PLACEHOLDERS = [
  "{{CURRENT_DATETIME}}",
  "{{CITATION_GUIDANCE}}",
  "{{REMINDER_TAG_DESCRIPTION}}",
  "{{DIAGRAM_GUIDANCE}}",
] as const;
// The `{{` menu leaves out `{{CITATION_GUIDANCE}}`: these prompts render it
// with citations off, so it is empty there, and the reminders carry the
// citation rules. A saved one still counts as filled in.
const MENU_SYSTEM_PLACEHOLDERS = [
  "{{CURRENT_DATETIME}}",
  "{{REMINDER_TAG_DESCRIPTION}}",
  "{{DIAGRAM_GUIDANCE}}",
] as const;
export type MenuSystemPlaceholder = (typeof MENU_SYSTEM_PLACEHOLDERS)[number];
const SYSTEM_PLACEHOLDER_TOKENS: ReadonlySet<string> = new Set(
  SYSTEM_PLACEHOLDERS
);

const USER_PLACEHOLDER_KEYS: ReadonlySet<string> = new Set(
  USER_PLACEHOLDERS.map((placeholder) => placeholder.key)
);

// As `onyx/prompts/prompt_utils.py:_USER_PLACEHOLDER_RE` reads it.
const USER_PLACEHOLDER_TOKEN = /^\{\{\s*user\.([a-zA-Z_][a-zA-Z0-9_]*)\s*\}\}$/;

/** The placeholders that a prompt gets. Agent instructions, agent reminders
 * and project instructions get the user and the system ones; the admin
 * system prompt gets only the system ones. */
export type PlaceholderScope = "agent" | "system";

const FILLED_BY: Record<PlaceholderScope, (token: string) => boolean> = {
  system: (token) => SYSTEM_PLACEHOLDER_TOKENS.has(token),
  agent: (token) =>
    SYSTEM_PLACEHOLDER_TOKENS.has(token) ||
    USER_PLACEHOLDER_KEYS.has(USER_PLACEHOLDER_TOKEN.exec(token)?.[1] ?? ""),
};

/** The marks check of a prompt in `scope`. With the caller's `values`, a
 * placeholder that has no value for the caller now is `empty`; while they
 * load, it is `filled`. */
export function placeholderCheck(
  scope: PlaceholderScope,
  values: Readonly<Record<string, string>> | undefined
): PlaceholderCheck {
  return (token) => {
    if (!FILLED_BY[scope](token)) return "unknown";
    if (values === undefined) return "filled";
    return previewPlaceholder(token, values)?.kind === "empty"
      ? "empty"
      : "filled";
  };
}

const WEEKDAYS = [
  "Sunday",
  "Monday",
  "Tuesday",
  "Wednesday",
  "Thursday",
  "Friday",
  "Saturday",
];
const MONTHS = [
  "January",
  "February",
  "March",
  "April",
  "May",
  "June",
  "July",
  "August",
  "September",
  "October",
  "November",
  "December",
];

/** What a known placeholder becomes in the caller's chat now. */
export type PlaceholderPreview =
  | { kind: "value"; value: string }
  | { kind: "empty" }
  | { kind: "guidance" };

/** The preview of `token`, a placeholder that its prompt fills in. `values`
 * are the caller's `{{user.<key>}}` values; undefined while they load, when a
 * user placeholder has no preview (null). */
export function previewPlaceholder(
  token: string,
  values: Readonly<Record<string, string>> | undefined,
  now: Date = new Date()
): PlaceholderPreview | null {
  const key = USER_PLACEHOLDER_TOKEN.exec(token)?.[1];
  if (key !== undefined) {
    if (values === undefined) return null;
    const value = values[key];
    return value ? { kind: "value", value } : { kind: "empty" };
  }
  if (token === "{{CURRENT_DATETIME}}") {
    // The model reads the English text of
    // `onyx/prompts/prompt_utils.py:get_current_llm_day_time`, so the preview
    // is that text in the browser's time zone, not a translated date.
    const timeZone = Intl.DateTimeFormat().resolvedOptions().timeZone;
    const day = String(now.getDate()).padStart(2, "0");
    const value =
      `${WEEKDAYS[now.getDay()]} ${MONTHS[now.getMonth()]} ${day}, ` +
      `${now.getFullYear()} (${timeZone})`;
    return { kind: "value", value };
  }
  return { kind: "guidance" };
}

/** The `{{` menu entries of a prompt in `scope`: the user placeholders (agent
 * scope) and the system ones, each with its value for the caller now. */
export function placeholderEntries(
  scope: PlaceholderScope,
  values: Readonly<Record<string, string>> | undefined,
  describe: Readonly<Record<MenuSystemPlaceholder, string>>,
  now: Date = new Date()
): PickerPlaceholder[] {
  const entry = (token: string, description: string): PickerPlaceholder => {
    const preview = previewPlaceholder(token, values, now);
    return {
      kind: "placeholder",
      token,
      description,
      value: preview?.kind === "value" ? preview.value : undefined,
    };
  };
  return [
    ...(scope === "agent"
      ? USER_PLACEHOLDERS.map((placeholder) =>
          entry(`{{user.${placeholder.key}}}`, placeholder.label)
        )
      : []),
    ...MENU_SYSTEM_PLACEHOLDERS.map((token) => entry(token, describe[token])),
  ];
}
