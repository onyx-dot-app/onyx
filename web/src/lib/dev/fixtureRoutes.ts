import { marketplacePluginCopy } from "./marketplaceExamples";
import type {
  AdminIntegrationDetail,
  FileChange,
  MemberIntegrationDetail,
  PluginHook,
  PluginActivityEvent,
  SkillVersionResponse,
} from "@onyx-ai/shared/api";
import type { SkillEditableDetail } from "@/lib/skills/types";
import type { LLMProviderResponse } from "@/lib/languageModels/types";
import { SWR_KEYS } from "@/lib/swr-keys";
import { agents, integrations, skills } from "./catalogExamples";
import { chatExamples, projectFiles } from "./chatExamples";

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

function bundleHooks(records: PluginHook[]) {
  const events = Map.groupBy(records, (hook) => hook.event);
  return Object.fromEntries(
    Array.from(events, ([event, entries]) => {
      const groups = Map.groupBy(entries, (hook) => hook.matcher ?? undefined);
      return [
        event,
        Array.from(groups, ([matcher, hooks]) => ({
          matcher,
          hooks: hooks.map((hook) => ({
            type: hook.type,
            command: hook.command ?? undefined,
            arguments: hook.arguments ?? undefined,
            timeout: hook.timeout_seconds ?? undefined,
            onFailure: hook.block_on_failure ? "block" : undefined,
          })),
        })),
      ];
    })
  );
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
    const mcpServers = Object.fromEntries(
      skill.plugin.needs.map(({ name, transport, url }) => [
        name,
        {
          type: transport === "streamable_http" ? "http" : transport,
          url: url ?? undefined,
        },
      ])
    );
    files.set(
      ".claude-plugin/plugin.json",
      JSON.stringify({ ...skill.plugin.manifest, mcpServers }, null, 2)
    );
    if (skill.plugin.hooks.length)
      files.set(
        "hooks/hooks.json",
        JSON.stringify({ hooks: bundleHooks(skill.plugin.hooks) }, null, 2)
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
  const previousId = version.replace("dev-version-", "dev-version-1000");
  const versions: SkillVersionResponse[] = [version, previousId].map(
    (id, index) => ({
      id,
      version_number: number - index,
      created_at: index ? (skill.created_at ?? at) : at,
      created_by_email: by_email,
      is_current: !index,
      // As in get_version_user_runs, access selects a version independently of installation.
      user_runs: !index,
      review_status:
        skill.published_version_number === number - index
          ? "published"
          : skill.denied_review?.version_number === number - index
            ? "denied"
            : skill.pending_version_number === number - index
              ? "pending"
              : "draft",
      manifest_version: skill.plugin?.manifest
        ? index
          ? "1.0.0"
          : skill.plugin.manifest.version
        : null,
    })
  );
  if (path === SWR_KEYS.pluginVersions(id)) return json(versions);
  if (path === SWR_KEYS.pluginActivity(id)) {
    const events = versions.flatMap<PluginActivityEvent>((row) => {
      const {
        id,
        version_number,
        created_at: at,
        created_by_email: by_email,
        review_status,
      } = row;
      const saved = { at, version_number, by_email };
      const activity: PluginActivityEvent[] = [
        { ...saved, id, kind: "version_saved" },
      ];
      if (review_status !== "draft")
        activity.unshift({
          ...saved,
          id: id + "-request",
          kind: "review_requested",
        });
      if (review_status === "published" || review_status === "denied")
        activity.unshift({
          ...saved,
          id: id + "-decision",
          kind: review_status === "denied" ? "denied" : "approved",
          by_email: "reviewer@example.invalid",
          reason: skill.denied_review?.reason,
        });
      return activity;
    });
    return json(events);
  }
  const prior = versions[1];
  if (!prior) return;
  const previous: SkillEditableDetail = {
    ...skill,
    current_version_id: previousId,
    current_version_number: prior.version_number,
    instructions_markdown: skill.description,
    plugin: skill.plugin && {
      ...skill.plugin,
      manifest: skill.plugin.manifest && {
        ...skill.plugin.manifest,
        version: prior.manifest_version ?? null,
      },
      skills: skill.plugin.skills.slice(0, 1),
      hooks: [],
    },
  };
  const history = [skill, previous];
  const selected =
    path.startsWith(SWR_KEYS.pluginVersion(id, previousId) + "/") ||
    path === SWR_KEYS.pluginVersion(id, previousId)
      ? previous
      : skill;
  const base = SWR_KEYS.pluginVersion(
    id,
    selected === previous ? previousId : version
  );
  const files = versionFiles(selected);
  const comparisonId = query.get("base_version_id");
  const comparison = comparisonId
    ? history.find((row) => row.current_version_id === comparisonId)
    : history.find(
        (row) => row.current_version_number === skill.published_version_number
      );
  if (comparisonId && !comparison)
    return json({ detail: "Unknown version" }, { status: 404 });
  const before = comparison
    ? versionFiles(comparison)
    : new Map<string, string>();
  if (path === base + "/bundle") return bundle(files);
  if (path === base + "/file" || path === SWR_KEYS.userSkill(id) + "/file") {
    const filename = query.get("path") ?? "";
    const text = files.get(filename) ?? null;
    const original = before.get(filename) ?? null;
    if (text === null && original === null)
      return json({ detail: "Unknown file" }, { status: 404 });
    return json(
      path === base + "/file"
        ? { text, published_text: text === original ? null : original }
        : { text }
    );
  }
  const size = (text: string) => new TextEncoder().encode(text).length;
  if (path === base)
    return json({
      ...selected,
      files: skill.plugin
        ? Array.from(files, ([path, text]) => ({ path, size: size(text) }))
        : [],
    });
  if (
    path ===
    SWR_KEYS.pluginVersionChanges(
      id,
      selected === previous ? previousId : version
    )
  ) {
    const changes: FileChange[] = [];
    for (const [path, text] of files) {
      if (before.get(path) !== text)
        changes.push({
          path,
          size: size(text),
          status: before.has(path) ? "modified" : "added",
        });
    }
    for (const [path, text] of before) {
      if (!files.has(path))
        changes.push({ path, size: size(text), status: "removed" });
    }
    return json(changes);
  }
}

function integrationActions(
  integration: (typeof integrations)[number]
): MemberIntegrationDetail["actions"] {
  if (integration.access.state === "not_available") return [];
  const key = integration.name.toLowerCase().replaceAll(" ", "_");
  return [
    {
      id: integration.id * 10,
      key: "search_" + key,
      display_name: "Search " + integration.name,
      description: integration.description,
      available: true,
      read_only: true,
      default_policy: "auto",
      admin_policy: null,
      effective_admin_policy: "auto",
      user_policy: null,
      always_asks: false,
      argument_names: ["query"],
      can_test: false,
    },
    {
      id: integration.id * 10 + 1,
      key: "export_" + key,
      display_name: "Export results",
      description: "Save matching records to a report.",
      available: true,
      read_only: false,
      default_policy: "ask",
      admin_policy: "ask",
      effective_admin_policy: "ask",
      user_policy: integration.users_can_save_always_allow ? "allow" : null,
      always_asks: !integration.users_can_save_always_allow,
      argument_names: ["filter", "format"],
      can_test: false,
    },
    {
      id: integration.id * 10 + 2,
      key: "archive_" + key,
      display_name: "Archive records",
      description: "Move selected records to the archive.",
      available: false,
      read_only: null,
      default_policy: "ask",
      admin_policy: "blocked",
      effective_admin_policy: "blocked",
      user_policy: null,
      always_asks: false,
      argument_names: ["ids"],
      can_test: false,
    },
  ];
}

export function fixtureResponse(url: string, method: string) {
  const { pathname: path, searchParams } = new URL(url, "http://localhost");
  if (method !== "GET")
    return json({ detail: "Local examples are read-only." }, { status: 409 });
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
  for (const project of projects) {
    const base = `${SWR_KEYS.userProjects}/${project.id}`;
    const listing = `${SWR_KEYS.userProjects}/files/${project.id}`;
    if (path === base) return json(project);
    if (path === base + "/instructions")
      return json({ instructions: project.instructions });
    if (path.startsWith("/api/chat/file/")) {
      const match = projectFiles(project, chats).find(
        ({ metadata }) => path === "/api/chat/file/" + metadata.file_id
      );
      if (match)
        return download(
          match.metadata.name,
          match.text,
          match.metadata.file_type
        );
      continue;
    }
    if (path !== listing && !path.startsWith(base + "/")) continue;
    const files = projectFiles(project, chats).map(({ metadata }) => metadata);
    if (path === base + "/token-count")
      return json({
        total_tokens: files.reduce(
          (sum, file) => sum + (file.token_count ?? 0),
          0
        ),
      });
    if (path === base + "/details")
      return json({ project, files, persona_id_to_is_featured: {} });
    if (path === listing) return json(files);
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
  if (/^\/api\/scheduled-tasks\/dev-task-\d+\/action-policies$/.test(path))
    return json([]);
  const prefix = SWR_KEYS.userSkill("");
  const pluginId =
    path.startsWith(prefix) && path.slice(prefix.length).split("/")[0];
  const skill = pluginId && marketplacePluginCopy(skills, pluginId);
  if (skill) {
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
        action_count: integrationActions(integration).length,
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
      return json<MemberIntegrationDetail>({
        ...integration,
        actions: integrationActions(integration),
      });
    if (path === SWR_KEYS.integrationActionPolicies(integration.id))
      return json({
        users_can_save_always_allow: integration.users_can_save_always_allow,
        actions: integrationActions(integration),
      });
  }
  return json({ detail: "Unknown example" }, { status: 404 });
}
