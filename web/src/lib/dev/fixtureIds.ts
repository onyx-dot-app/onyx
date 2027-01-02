// These sessions use the real chat API. Never route them to fixture responses.
export function isMockChatId(id: string | null | undefined) {
  return (
    process.env.NODE_ENV !== "production" &&
    !!id &&
    /^4f4e5958-[0-9a-f]{4}-8[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test(
      id
    )
  );
}

// Plugins require UUID syntax. Reserve a zero-version range for their examples.
export function isFixtureId(id: string | number | undefined | null) {
  return (
    process.env.NODE_ENV !== "production" &&
    id != null &&
    /^(?:dev-(?:chat|task|run|file|version)-\d+|00000000-0000-0000-0000-00001986[01]\d{3}|9860000\d{3})$/.test(
      String(id)
    )
  );
}

// Match the resource identifier only. Later segments can be user filenames.
const fixtureCollections = new Set([
  "chat/get-chat-session",
  "chat/chat-session",
  "chat/delete-chat-session",
  "chat/end-incognito-session",
  "chat/stop-chat-session",
  "chat/sessions",
  "chat/file",
  "user/projects",
  "user/projects/file",
  "user/projects/files",
  "persona",
  "admin/persona",
  "llm/persona",
  "scheduled-tasks",
  "scheduled-tasks/chat-sessions",
  "plugins",
  "marketplaces",
  "integrations",
  "admin/integrations",
  "integrations/agents",
  "action-policies/integration",
]);

export function isFixtureRoute(path: readonly string[]): boolean {
  return path.some(
    (segment, index) =>
      isFixtureId(segment) &&
      (fixtureCollections.has(path.slice(0, index).join("/")) ||
        (index === 3 && path[0] === "plugins" && path[2] === "versions"))
  );
}
