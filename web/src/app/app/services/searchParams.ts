export const SEARCH_PARAM_NAMES = {
  CHAT_ID: "chatId",
  SEARCH_ID: "searchId",
  ARTIFACT_ID: "artifactId",
  ARTIFACT_VERSION: "artifactVersion",
  AGENT_ID: "agentId",
  SUBAGENT_ID: "subagent",
  PROJECT_ID: "projectId",
  SCHEDULED_TASK_ID: "scheduledTask",
  ALL_MY_DOCUMENTS: "allMyDocuments",
  TEMPERATURE: "temperature",
  MODEL_VERSION: "model-version",
  SYSTEM_PROMPT: "system-prompt",
  STRUCTURED_MODEL: "structured-model",
  USER_PROMPT: "user-prompt",
  SKILLS: "skills",
  SUBMIT_ON_LOAD: "submit-on-load",
  TITLE: "title",
  FILES: "files",
  SEEDED: "seeded",
  SEND_ON_LOAD: "send-on-load",

  SKIP_RELOAD: "skip-reload",
} as const;

export type SearchParamName =
  (typeof SEARCH_PARAM_NAMES)[keyof typeof SEARCH_PARAM_NAMES];

/** Params that act once, when the page opens with them. A link back to the
 * page drops them, so it does not prefill or send the prompt again. */
export const ONE_SHOT_SEARCH_PARAMS: readonly string[] = [
  SEARCH_PARAM_NAMES.SUBMIT_ON_LOAD,
  SEARCH_PARAM_NAMES.SEND_ON_LOAD,
  SEARCH_PARAM_NAMES.USER_PROMPT,
  SEARCH_PARAM_NAMES.SKILLS,
  SEARCH_PARAM_NAMES.TITLE,
];

export function shouldSubmitOnLoad(searchParams: URLSearchParams | null) {
  const rawSubmitOnLoad = searchParams?.get(SEARCH_PARAM_NAMES.SUBMIT_ON_LOAD);
  if (rawSubmitOnLoad === "true" || rawSubmitOnLoad === "1") {
    return true;
  }
  return false;
}
