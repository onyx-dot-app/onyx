import type {
  AdminIntegrationDetail,
  MemberIntegrationDetail,
  PluginActivityEvent,
  SkillVersionResponse,
} from "@onyx-ai/shared/api";
import type { SkillEditableDetail } from "@/lib/skills/types";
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

function versionFiles(skill: SkillEditableDetail) {
  const files = new Map<string, string>();
  const markdown = (name: string, description: string, instructions: string) =>
    `---\nname: ${name}\ndescription: ${description}\n---\n\n${instructions}\n`;
  if (skill.plugin) {
    files.set(
      "README.md",
      `# ${skill.name}\n\n${skill.instructions_markdown}\n`
    );
    files.set(
      ".claude-plugin/plugin.json",
      JSON.stringify(skill.plugin.manifest, null, 2)
    );
    for (const child of skill.plugin.skills) {
      files.set(
        `${child.path}/SKILL.md`,
        markdown(child.name, child.description, child.description)
      );
    }
  } else {
    files.set(
      "SKILL.md",
      markdown(skill.name, skill.description, skill.instructions_markdown)
    );
  }
  return files;
}

function bundle(files: Map<string, string>) {
  return new Response(
    new ReadableStream<Uint8Array>({
      async start(controller) {
        const { ZipWriter, TextReader, Uint8ArrayWriter } =
          await import("@zip.js/zip.js");
        const writer = new ZipWriter(new Uint8ArrayWriter(), {
          useWebWorkers: false,
        });
        for (const [path, text] of files)
          await writer.add(path, new TextReader(text));
        controller.enqueue(await writer.close());
        controller.close();
      },
    }),
    { headers: { "Content-Type": "application/zip" } }
  );
}

function versionResponse(
  skill: SkillEditableDetail,
  path: string,
  query: URLSearchParams
) {
  const {
    id,
    current_version_id: version,
    current_version_number: number,
    updated_at: at,
    author_email: by_email,
  } = skill;
  if (!version || !number || !at) return;
  if (path === SWR_KEYS.pluginVersions(id))
    return json<SkillVersionResponse[]>([
      {
        id: version,
        version_number: number,
        created_at: at,
        created_by_email: by_email,
        is_current: true,
        review_status: skill.denied_review
          ? "denied"
          : skill.pending_version_number
            ? "pending"
            : skill.published_version_number
              ? "published"
              : "draft",
        manifest_version: skill.plugin?.manifest?.version,
      },
    ]);
  if (path === SWR_KEYS.pluginActivity(id)) {
    const saved = { at, version_number: number, by_email };
    const events: PluginActivityEvent[] = [
      { ...saved, id: version, kind: "version_saved" },
    ];
    if (skill.pending_version_number || skill.denied_review)
      events.unshift({
        ...saved,
        id: version + "-request",
        kind: "review_requested",
      });
    if (skill.denied_review)
      events.unshift({
        ...saved,
        id: version + "-denial",
        kind: "denied",
        by_email: "reviewer@example.invalid",
        reason: skill.denied_review.reason,
      });
    return json(events);
  }
  const base = SWR_KEYS.pluginVersion(id, version);
  const files = versionFiles(skill);
  if (path === base + "/bundle") return bundle(files);
  if (path === base + "/file" || path === SWR_KEYS.userSkill(id) + "/file") {
    const text = files.get(query.get("path") ?? "");
    if (text === undefined)
      return json({ detail: "Unknown file" }, { status: 404 });
    return json(
      path === base + "/file"
        ? {
            text,
            published_text:
              skill.published_version_number === number ? text : null,
          }
        : { text }
    );
  }
  const entries = Array.from(files, ([path, text]) => ({
    path,
    size: new TextEncoder().encode(text).length,
  }));
  if (path === base)
    return json({ ...skill, files: skill.plugin ? entries : [] });
  if (path === SWR_KEYS.pluginVersionChanges(id, version)) {
    const comparison = query.get("base_version_id");
    if (comparison && comparison !== version)
      return json({ detail: "Unknown version" }, { status: 404 });
    return json(
      comparison || skill.published_version_number === number
        ? []
        : entries.map((file) => ({ ...file, status: "added" }))
    );
  }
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
    if (!path.startsWith(SWR_KEYS.userSkill(skill.id))) continue;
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
        SWR_KEYS.pluginSharing(skill.id),
        SWR_KEYS.editablePlugin(skill.id),
        SWR_KEYS.userSkillPreview(skill.id),
      ].includes(path)
    )
      return json(skill);
    const response = versionResponse(skill, path, searchParams);
    if (response) return response;
  }
  for (const integration of integrations) {
    if (
      path === SWR_KEYS.integrationConfiguration(integration.id) &&
      integration.private_to_you &&
      integration.shape === "mcp_server" &&
      integration.server_url
    ) {
      return json<AdminIntegrationDetail>({
        ...integration,
        created_by_email: null,
        action_count: 0,
        state: "available",
        setup_reason: null,
        message: null,
        organization_status: null,
        can_manage: false,
        can_delete: false,
        config: {
          shape: integration.shape,
          server_url: integration.server_url,
          transport: "STREAMABLE_HTTP",
          sends_chat_file_ids: false,
          products: [],
          uses_onyx_client: false,
        },
        header_template: null,
        oauth_client: null,
        group_settings: [],
        user_grants: [],
        access_scope: { can_set_company_access: false, group_ids: [] },
        extra_server_urls: [],
      });
    }
    if (path === SWR_KEYS.integration(integration.id))
      return json<MemberIntegrationDetail>({ ...integration, actions: [] });
    if (path === SWR_KEYS.integrationActionPolicies(integration.id))
      return json({
        users_can_save_always_allow: integration.users_can_save_always_allow,
        actions: [],
      });
  }
  return json({ detail: "Unknown example" }, { status: 404 });
}
