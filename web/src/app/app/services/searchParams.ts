export const SEARCH_PARAM_NAMES = {
  CHAT_ID: "chatId",
  // A chat someone shared, opened read-only
  SHARED_CHAT_ID: "sharedChatId",
  SEARCH_ID: "searchId",
  // An artifact link opened from outside the chat: the chat opens the file's
  // version in its panel, then drops them
  ARTIFACT_ID: "artifactId",
  ARTIFACT_VERSION: "artifactVersion",
  AGENT_ID: "agentId",
  SUBAGENT_ID: "subagent",
  PROJECT_ID: "projectId",
  // The scheduled task whose run the open chat is; keeps the Scheduled window
  SCHEDULED_TASK_ID: "scheduledTask",
  ALL_MY_DOCUMENTS: "allMyDocuments",
  TEMPERATURE: "temperature",
  MODEL_VERSION: "model-version",
  SYSTEM_PROMPT: "system-prompt",
  STRUCTURED_MODEL: "structured-model",
  USER_PROMPT: "user-prompt",
  // The composer takes its message from session storage (`handOffChatPrompt`).
  PROMPT_HANDOFF: "prompt-handoff",
  SKILLS: "skills",
  // One skill to put in the composer as a picked mention (`skillChatHref`).
  SKILL: "skill",
  SUBMIT_ON_LOAD: "submit-on-load",
  TITLE: "title",
  FILES: "files",
  SEEDED: "seeded",
  SEND_ON_LOAD: "send-on-load",
} as const;

export type SearchParamName =
  (typeof SEARCH_PARAM_NAMES)[keyof typeof SEARCH_PARAM_NAMES];

/** Params that act once, when the page opens with them. A link back to the
 * page drops them, so it does not prefill or send the prompt again. */
export const ONE_SHOT_SEARCH_PARAMS: readonly string[] = [
  SEARCH_PARAM_NAMES.SUBMIT_ON_LOAD,
  SEARCH_PARAM_NAMES.SEND_ON_LOAD,
  SEARCH_PARAM_NAMES.USER_PROMPT,
  SEARCH_PARAM_NAMES.PROMPT_HANDOFF,
  SEARCH_PARAM_NAMES.SKILLS,
  SEARCH_PARAM_NAMES.SKILL,
  SEARCH_PARAM_NAMES.TITLE,
];

function isEnabledFlag(
  searchParams: URLSearchParams | null,
  name: SearchParamName
) {
  const raw = searchParams?.get(name);
  return raw === "true" || raw === "1";
}

export function shouldSubmitOnLoad(searchParams: URLSearchParams | null) {
  return isEnabledFlag(searchParams, SEARCH_PARAM_NAMES.SUBMIT_ON_LOAD);
}

export function shouldSendOnLoad(searchParams: URLSearchParams | null) {
  return isEnabledFlag(searchParams, SEARCH_PARAM_NAMES.SEND_ON_LOAD);
}
