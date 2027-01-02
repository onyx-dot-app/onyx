import type { useTranslations } from "next-intl";
import { format } from "date-fns";
import type { PlaceholderCheck } from "@/lib/richInputMarks";
import type { PickerPlaceholder } from "@/lib/skills/picker";
import { USER_PLACEHOLDERS } from "@/lib/agents/userPlaceholders";

/** The tokens that the backend fills in every prompt
 * (`onyx/prompts/chat_prompts.py` `*_REPLACEMENT_PAT`) and that the `{{`
 * menu offers, each with the key of its description. */
const MENU_SYSTEM_TOKENS = [
  ["{{CURRENT_DATETIME}}", "currentDatetime"],
  ["{{REMINDER_TAG_DESCRIPTION}}", "reminderTag"],
  ["{{DIAGRAM_GUIDANCE}}", "diagramGuidance"],
] as const;
// The menu leaves out `{{CITATION_GUIDANCE}}`: these prompts render it with
// citations off, so it is empty there. A saved one still counts as filled in.
const SYSTEM_TOKENS: readonly string[] = [
  ...MENU_SYSTEM_TOKENS.map(([token]) => token),
  "{{CITATION_GUIDANCE}}",
];
// As `onyx/prompts/prompt_utils.py:_USER_PLACEHOLDER_RE` reads it.
const USER_TOKEN = /^\{\{\s*user\.([a-zA-Z_][a-zA-Z0-9_]*)\s*\}\}$/;

/** The placeholders that a prompt gets. Agent instructions, agent reminders
 * and project instructions get the user and the system ones; the admin
 * system prompt gets only the system ones. */
export type PlaceholderScope = "agent" | "system";
/** The caller's `{{user.<key>}}` values; undefined while they load. */
export type PlaceholderValues = Readonly<Record<string, string>> | undefined;

/** What a placeholder becomes in the caller's chat now. */
export type PlaceholderPreview =
  | { kind: "value"; value: string }
  | { kind: "empty" | "guidance" | "loading" | "unknown" };

export function previewPlaceholder(
  scope: PlaceholderScope,
  token: string,
  values: PlaceholderValues,
  now: Date = new Date()
): PlaceholderPreview {
  const key = USER_TOKEN.exec(token)?.[1];
  if (scope === "agent" && USER_PLACEHOLDERS.some((user) => user.key === key)) {
    const value = values?.[key ?? ""];
    if (value) return { kind: "value", value };
    return { kind: values ? "empty" : "loading" };
  }
  if (token === "{{CURRENT_DATETIME}}") {
    // The English text the model reads
    // (`onyx/prompts/prompt_utils.py:get_current_llm_day_time`), in the
    // browser's time zone.
    const { timeZone } = Intl.DateTimeFormat().resolvedOptions();
    const value = `${format(now, "EEEE MMMM dd, yyyy")} (${timeZone})`;
    return { kind: "value", value };
  }
  return { kind: SYSTEM_TOKENS.includes(token) ? "guidance" : "unknown" };
}

/** The marks check of a prompt in `scope`. */
export function placeholderCheck(
  scope: PlaceholderScope,
  values: PlaceholderValues
): PlaceholderCheck {
  return (token) => {
    const { kind } = previewPlaceholder(scope, token, values);
    return kind === "unknown" || kind === "empty" ? kind : "filled";
  };
}

/** The `{{` menu entries of a prompt in `scope`, with their values now. `t`
 * reads `chat.input.placeholders`. */
export function placeholderEntries(
  scope: PlaceholderScope,
  values: PlaceholderValues,
  t: ReturnType<typeof useTranslations<"chat.input.placeholders">>
): PickerPlaceholder[] {
  const entry = (token: string, description: string): PickerPlaceholder => {
    const preview = previewPlaceholder(scope, token, values);
    return {
      kind: "placeholder",
      token,
      description:
        preview.kind === "value"
          ? t("withValue", { description, value: preview.value })
          : description,
    };
  };
  const users = scope === "agent" ? USER_PLACEHOLDERS : [];
  return [
    ...users.map(({ key, label }) => entry(`{{user.${key}}}`, label)),
    ...MENU_SYSTEM_TOKENS.map(([token, key]) => entry(token, t(key))),
  ];
}
