import type { LLMProviderResponse } from "@/lib/languageModels/types";
import { SWR_KEYS } from "@/lib/swr-keys";
import { agents, automations, integrations, skills } from "./catalogExamples";
import { ChatFileType } from "@/app/app/types";
import { UserFileStatus, type ProjectFile } from "@/lib/projects/types";
import { chatExamples, metrics } from "./chatExamples";

function json<T>(value: T, init?: ResponseInit) {
  return new Response(JSON.stringify(value), {
    ...init,
    headers: { "Content-Type": "application/json" },
  });
}

function download(name: string, content: string, type = "text/plain") {
  return new Response(content, {
    headers: {
      "Content-Type": type,
      "Content-Disposition": `inline; filename="${name}"`,
    },
  });
}

export function fixtureResponse(url: string, method: string) {
  const { pathname: path, searchParams } = new URL(url, "http://localhost");
  if (method !== "GET")
    return json({ detail: "Local examples are read-only." }, { status: 409 });
  if (path === "/api/chat/file/dev-file-0")
    return download("metrics.csv", metrics, "text/csv");
  const now = Date.now();
  const { chats, projects } = chatExamples(now, "dev");
  for (const chat of chats) {
    const id = chat.chat_session_id;
    if (path === `/api/chat/get-chat-session/${id}`) return json(chat);
    if (path === SWR_KEYS.sharedChatStatus(id))
      return json({
        is_processing: false,
        latest_message_id: chat.messages.at(-1)?.message_id,
      });
    if (path === SWR_KEYS.chatSessionStatus(id))
      return json({
        is_processing: false,
        current_stream: null,
        has_startable_input: false,
        has_active_subagents: false,
        approvals_version: "",
        latest_response_id: null,
      });
    if (
      path === SWR_KEYS.pendingChatMessages(id) ||
      path === SWR_KEYS.chatSessionAgents(id)
    )
      return json([]);
    if (path === SWR_KEYS.chatScheduledRun(id)) return json(null);
  }
  for (const [i, project] of projects.entries()) {
    const fileId = `dev-file-${i + 1}`;
    const notes = chats
      .filter((c) =>
        project.chat_sessions.some((s) => s.id === c.chat_session_id)
      )
      .flatMap((c) => [c.description, ...c.messages.map((m) => m.message)])
      .filter(Boolean)
      .join("\n\n");
    const file: ProjectFile = {
      id: fileId,
      file_id: fileId,
      project_id: project.id,
      user_id: project.user_id,
      name: project.name + " notes.txt",
      status: UserFileStatus.COMPLETED,
      created_at: project.created_at,
      last_accessed_at: project.created_at,
      file_type: "text/plain",
      chat_file_type: ChatFileType.PLAIN_TEXT,
      token_count: Math.ceil(notes.length / 4),
      chunk_count: 1,
    };
    if (path === "/api/chat/file/" + fileId) return download(file.name, notes);
    const base = `${SWR_KEYS.userProjects}/${project.id}`;
    if (path === base + "/token-count")
      return json({ total_tokens: file.token_count });
    if (path === base) return json(project);
    if (path === base + "/details")
      return json({
        project,
        files: [file],
        persona_id_to_is_featured: {},
      });
    if (path === base + "/instructions")
      return json({ instructions: project.instructions });
    if (path === `${SWR_KEYS.userProjects}/files/${project.id}`)
      return json([file]);
  }
  for (const agent of agents) {
    if (path === SWR_KEYS.llmProvidersForAgent(agent.id))
      return json<LLMProviderResponse<never>>({
        providers: [],
        default_text: null,
        default_vision: null,
        default_search_selection: null,
        default_chat_naming: null,
        default_memory_dreaming: null,
      });
    if (path === SWR_KEYS.agent(agent.id)) return json(agent);
    if (path === SWR_KEYS.agentIntegrationIds(agent.id)) return json([]);
  }
  for (const task of automations(now)) {
    if (path === SWR_KEYS.chatScheduledTask(task.id)) return json(task);
    if (path === SWR_KEYS.chatScheduledTaskRuns(task.id))
      return json({
        items: task.last_run
          ? [
              {
                ...task.last_run,
                error_detail:
                  task.last_run.status === "FAILED"
                    ? task.last_run.summary
                    : null,
              },
            ]
          : [],
        next_cursor: null,
      });
    if (path === SWR_KEYS.chatScheduledTaskActionPolicies(task.id))
      return json([]);
  }
  for (const skill of skills) {
    if (
      path === SWR_KEYS.userSkillPreview(skill.id) &&
      searchParams.has("path")
    ) {
      const child = skill.plugin?.skills.find(
        (item) => item.path === searchParams.get("path")
      );
      if (!child) return json({ detail: "Unknown skill" }, { status: 404 });
      return json({
        ...skill,
        name: child.name,
        description: child.description,
        instructions_markdown: child.description,
      });
    }
    if (
      [
        SWR_KEYS.userSkill(skill.id),
        SWR_KEYS.editablePlugin(skill.id),
        SWR_KEYS.userSkillPreview(skill.id),
      ].includes(path)
    )
      return json(skill);
    if (path === SWR_KEYS.pluginVersions(skill.id)) return json([]);
  }
  for (const integration of integrations) {
    if (path === SWR_KEYS.integration(integration.id)) return json(integration);
    if (path === SWR_KEYS.integrationActionPolicies(integration.id))
      return json({ users_can_save_always_allow: false, actions: [] });
  }
  return json({ detail: "Unknown example" }, { status: 404 });
}
