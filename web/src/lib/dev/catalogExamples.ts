import type { WorkspaceSeedState } from "@onyx-ai/shared/api";
import { recordedTask } from "./runs";
import type { FullAgent } from "@/lib/agents/types";
import type {
  ScheduledTaskDetail,
  ScheduledTaskRunStatus,
  ScheduledTaskStatus,
  TaskIntegrationProblem,
  EditorState,
} from "@/lib/scheduledTasks/taskTypes";
import type {
  MemberIntegration,
  IntegrationStateReason,
} from "@/lib/integrations/types";
import { marketplacePlugins } from "./marketplaceExamples";
import type { SkillEditableDetail } from "@/lib/skills/types";

const agentExamples = [
  [
    "Release editor",
    "Turn merged changes into release notes for customers.",
    "Write release notes for this sprint.",
    "PUBLIC",
    "VIEWER",
    ["Writing"],
  ],
  [
    "Research librarian",
    "Compare sources, highlight disagreement and cite every claim.",
    "What did we learn from the last five interviews?",
    "PRIVATE",
    "OWNER",
    [],
  ],
  [
    "SQL reviewer",
    "Review analytics queries for joins, missing values and cost.",
    "Help me validate a retention query.",
    "SHARED",
    "EDITOR",
    ["Data", "Engineering"],
  ],
  [
    "Incident coordinator",
    "Summarize incident updates into a timeline and assign next steps.",
    "Prepare the handoff for the next shift.",
    "PUBLIC",
    "OWNER",
    ["Operations"],
  ],
  [
    "Accessibility coach",
    "Check interaction designs for keyboard and screen reader support.",
    "Review a multi-step registration form.",
    "SHARED",
    "VIEWER",
    ["Design"],
  ],
  [
    "Customer onboarding and account renewal specialist",
    "Prepare account plans from call notes, open issues and renewal dates. Separate customer commitments from internal goals and identify missing information.",
    "Build a first-month plan for a new enterprise account.",
    "SHARED",
    "OWNER",
    ["Sales", "Research", "Operations", "Writing"],
  ],
  [
    "翻訳 · Translator",
    "Adapt product announcements for Japanese readers.",
    "Translate a launch email.",
    "PUBLIC",
    "EDITOR",
    ["Writing", "Localization"],
  ],
] as const;

const labels = [...new Set(agentExamples.flatMap((row) => [...row[5]]))];
export const agents: FullAgent[] = agentExamples.map(
  ([name, description, prompt, sharing_status, user_permission, tags], i) => {
    const shared = sharing_status === "SHARED";
    const group = { id: 9860000250, name: "Product team" };
    return {
      id: 9860000100 + i,
      name,
      description,
      starter_messages: [
        { name: "Get started", message: prompt },
        ...(i === 0
          ? [
              {
                name: "Shorten a draft",
                message: "Trim these notes to one sentence per change.",
              },
            ]
          : []),
      ],
      tools: [],
      document_sets: [],
      is_public: sharing_status === "PUBLIC",
      is_listed: sharing_status !== "PRIVATE",
      is_featured: i === 0,
      display_priority: i === 0 ? 1 : null,
      builtin_persona: false,
      owner: shared
        ? null
        : { id: "9860000251", email: "editor@example.invalid" },
      owner_group: shared ? group : null,
      user_permission,
      user_file_ids: [],
      groups: shared ? [group.id] : [],
      users: [],
      system_prompt: description,
      task_prompt: prompt,
      datetime_aware: i !== 2,
      replace_base_system_prompt: i === 2,
      search_start_date: null,
      permissions: {},
      user_shares: [],
      group_shares: shared
        ? [
            {
              group_id: group.id,
              group_name: group.name,
              permission: user_permission === "EDITOR" ? "EDITOR" : "VIEWER",
            },
          ]
        : [],
      public_permission: user_permission === "EDITOR" ? "EDITOR" : "VIEWER",
      sharing_status,
      admin_count: 1,
      ownership_vacant: false,
      integrations: [],
      labels: tags.map((name) => ({
        id: 9860000200 + labels.indexOf(name),
        name,
      })),
    };
  }
);

type IntegrationExample = [
  name: string,
  description: string,
  shape: MemberIntegration["shape"],
  mode: MemberIntegration["auth_mode"],
  method: MemberIntegration["auth_method"],
  state: MemberIntegration["access"]["state"],
  reason: IntegrationStateReason | null,
];

const integrationExamples: IntegrationExample[] = [
  [
    "Atlas issues",
    "Search issues, milestones, and release dates.",
    "mcp_server",
    "individual",
    "oauth2",
    "connected",
    null,
  ],
  [
    "Studio files",
    "Browse designs and review comments.",
    "mcp_server",
    "individual",
    "oauth2",
    "not_connected",
    "never_connected",
  ],
  [
    "Field notes",
    "Find interview recordings and transcripts.",
    "mcp_server",
    "shared",
    "oauth2",
    "connected",
    null,
  ],
  [
    "Northwind CRM",
    "Look up accounts, contacts, and sales opportunities.",
    "openapi",
    "individual",
    "oauth2",
    "not_connected",
    "sign_in_expired",
  ],
  [
    "Payroll",
    "View payslips and tax forms.",
    "graphql",
    "individual",
    "oauth2",
    "not_available",
    "no_access",
  ],
  [
    "Contracts",
    "Read signed agreements.",
    "mcp_server",
    "shared",
    "api_key",
    "not_available",
    "not_set_up",
  ],
  [
    "Drive search",
    "Search shared workspaces.",
    "mcp_server",
    "individual",
    "oauth2",
    "not_available",
    "missing_client",
  ],
  [
    "Help desk",
    "Find tickets by customer.",
    "openapi",
    "individual",
    "api_key",
    "not_available",
    "missing_header_template",
  ],
  [
    "Analytics",
    "Read workspace dashboards.",
    "openapi",
    "shared",
    "client_credentials",
    "not_available",
    "organization_not_connected",
  ],
  [
    "Weather",
    "Check regional forecasts.",
    "openapi",
    "none",
    null,
    "not_connected",
    "turned_off",
  ],
  [
    "Calendar",
    "List upcoming meetings.",
    "mcp_server",
    "individual",
    "oauth2",
    "not_connected",
    "sign_in_revoked",
  ],
  [
    "Mail archive",
    "Search team mailboxes.",
    "openapi",
    "individual",
    "oauth2",
    "not_connected",
    "sign_in_settings_changed",
  ],
  [
    "Roadmap",
    "Compare feature requests.",
    "graphql",
    "individual",
    "oauth2",
    "not_connected",
    "needs_more_access",
  ],
  [
    "Directory",
    "Find teammates by office.",
    "mcp_server",
    "individual",
    "onyx_login",
    "not_connected",
    "onyx_login_unavailable",
  ],
  [
    "Release registry",
    "List package versions.",
    "graphql",
    "individual",
    "api_key",
    "connected",
    null,
  ],
  [
    "Knowledge base",
    "Find approved answers.",
    "mcp_server",
    "shared",
    "managed",
    "connected",
    null,
  ],
  [
    "Public holidays",
    "Find local office closures.",
    "openapi",
    "none",
    null,
    "connected",
    null,
  ],
];

const connections: MemberIntegration[] = integrationExamples.map(
  ([name, description, shape, auth_mode, auth_method, state, reason], i) => {
    const shared = auth_mode === "shared";
    const required = shared && state === "connected";
    const disabled = reason === "turned_off";
    const apiKey = auth_method === "api_key";
    const privateToYou = i === 0;
    return {
      id: 9860000300 + i,
      kind: shape === "mcp_server" ? "mcp" : "api",
      shape,
      name,
      description,
      auth_mode,
      auth_method,
      credential_fields: apiKey
        ? [{ key: "token", label: "API key", secret: true }]
        : [],
      status: {
        state:
          state === "not_available"
            ? "not_set_up"
            : reason?.startsWith("sign_in_")
              ? "needs_reconnect"
              : state,
        reason,
        uses_organization_connection: shared,
      },
      access: {
        state,
        reason,
        message: null,
        required,
        installation_policy: required
          ? "REQUIRED"
          : reason === "no_access"
            ? "NOT_AVAILABLE"
            : disabled
              ? "DEFAULT"
              : "AVAILABLE",
        user_choice: required || state === "not_available" ? null : !disabled,
        user_enabled: state !== "not_available" && !disabled,
        can_manage: false,
      },
      users_can_save_always_allow: privateToYou,
      credential_values: {},
      server_url: `https://service-${i}.example.invalid/${shape}`,
      catalog_key: null,
      products: [],
      created_by_you: privateToYou,
      private_to_you: privateToYou,
      used_by_plugins: [],
    };
  }
);

function problem(
  kind: TaskIntegrationProblem["kind"],
  reason: IntegrationStateReason
): TaskIntegrationProblem {
  const integration = connections.find(
    (item) => item.access.reason === reason
  )!;
  return { kind, integration_id: integration.id, name: integration.name };
}

type Cadence =
  | "daily"
  | "monday"
  | "once"
  | "quarterHour"
  | "hourly"
  | "friday"
  | "threeDays";
type TaskExample = [
  name: string,
  prompt: string,
  status: ScheduledTaskStatus,
  run: ScheduledTaskRunStatus | null,
  cadence: Cadence,
  problems?: TaskIntegrationProblem[],
];
const tasks: TaskExample[] = [
  [
    "Morning digest",
    "Summarize overnight activity and list urgent follow-ups.",
    "ACTIVE",
    "SUCCEEDED",
    "daily",
  ],
  [
    "Weekly pipeline review",
    "Compare open deals against last Monday and flag changes.",
    "ACTIVE",
    "FAILED",
    "monday",
  ],
  [
    "Support queue recap",
    "Group new tickets by severity and highlight owners.",
    "PAUSED",
    "SKIPPED",
    "daily",
    [problem("needs_sign_in", "sign_in_expired")],
  ],
  [
    "Launch retrospective",
    "Collect launch feedback and summarize open questions.",
    "COMPLETED",
    "SUCCEEDED",
    "once",
  ],
  [
    "Design handoff",
    "List new review requests with links to the latest drafts.",
    "ACTIVE",
    null,
    "daily",
  ],
  [
    "Alert monitor",
    "Summarize new alerts and group duplicate events.",
    "ACTIVE",
    "RUNNING",
    "quarterHour",
  ],
  [
    "Invoice audit",
    "Check recent invoices for missing tax codes.",
    "ACTIVE",
    "QUEUED",
    "hourly",
  ],
  [
    "Status report",
    "Draft this week's status report for approval.",
    "ACTIVE",
    "AWAITING_APPROVAL",
    "friday",
  ],
  [
    "Backlog cleanup",
    "Find stale issues and suggest labels.",
    "PAUSED",
    "CANCELLED",
    "threeDays",
  ],
  [
    "Contract renewal reminder",
    "List contracts expiring in the next month.",
    "PAUSED",
    null,
    "daily",
    [
      problem("needs_admin", "missing_client"),
      problem("no_access", "no_access"),
      {
        kind: "removed",
        name: "Legacy archive",
        removed_id: 9860000400,
        integration_id: null,
      },
    ],
  ],
];

function schedule(now: number, cadence: Cadence) {
  const date = new Date(now);
  date.setUTCHours(9, 0, 0, 0);
  if (date.getTime() <= now) date.setUTCDate(date.getUTCDate() + 1);
  let editor: EditorState | null = {
    mode: "daily_weekly",
    payload: { time_of_day: "09:00", weekdays: [0, 1, 2, 3, 4, 5, 6] },
  };
  let description = "Every day at 09:00";
  let rule = "FREQ=DAILY";
  let cron: string | null = "0 9 * * *";
  if (cadence === "monday") {
    date.setUTCDate(date.getUTCDate() + ((8 - date.getUTCDay()) % 7));
    editor = {
      mode: "daily_weekly",
      payload: { time_of_day: "09:00", weekdays: [1] },
    };
    description = "Mondays at 09:00";
    rule = "FREQ=WEEKLY;BYDAY=MO";
    cron = "0 9 * * 1";
  } else if (cadence === "once") {
    date.setUTCDate(date.getUTCDate() - 1);
    rule = "FREQ=DAILY;COUNT=1";
    editor = null;
    cron = null;
    description = "Once at 09:00";
  } else if (cadence === "quarterHour" || cadence === "hourly") {
    const minutes = cadence === "quarterHour" ? 15 : 60;
    date.setTime((Math.floor(now / (60000 * minutes)) + 1) * 60000 * minutes);
    editor = {
      mode: "interval",
      payload:
        cadence === "quarterHour"
          ? { unit: "minutes", every: 15 }
          : { unit: "hours", every: 1 },
    };
    description = cadence === "quarterHour" ? "Every 15 minutes" : "Every hour";
    rule =
      cadence === "quarterHour" ? "FREQ=MINUTELY;INTERVAL=15" : "FREQ=HOURLY";
    cron = cadence === "quarterHour" ? "*/15 * * * *" : "0 * * * *";
  } else if (cadence === "friday") {
    date.setUTCDate(date.getUTCDate() + ((12 - date.getUTCDay()) % 7));
    cron = "0 9 * * 5";
    editor = { mode: "advanced", payload: { cron } };
    description = "Fridays at 09:00";
    rule = "FREQ=WEEKLY;BYDAY=FR";
  } else if (cadence === "threeDays") {
    editor = {
      mode: "interval",
      payload: { unit: "days", every: 3, time_of_day: "09:00" },
    };
    description = "Every three days at 09:00";
    rule = "FREQ=DAILY;INTERVAL=3";
    cron = null;
  }
  const start = new Date(date);
  if (cadence !== "once") start.setUTCDate(start.getUTCDate() - 7);
  return {
    human_readable_schedule: description,
    rrule: `DTSTART:${start.toISOString().slice(0, 19).replace(/[-:]/g, "")}\nRRULE:${rule}`,
    timezone: "UTC",
    cron_expression: cron,
    editor_mode: editor?.mode ?? "advanced",
    editor_state: editor,
    next: date.toISOString(),
  };
}

export function automations(
  now: number,
  workspace?: WorkspaceSeedState,
  scheduleTime = now
): (ScheduledTaskDetail & { unviewed_run_count: number })[] {
  const time = (hours: number) => new Date(now + hours * 3600000).toISOString();
  return tasks.map(
    ([name, prompt, status, base, cadence, problems = []], i) => {
      const run =
        workspace?.profiles.automations === "degraded" ? "FAILED" : base;
      const { next, ...settings } = schedule(scheduleTime, cadence);
      const active = status === "ACTIVE";
      const finished =
        run === "SUCCEEDED" ||
        run === "FAILED" ||
        run === "SKIPPED" ||
        run === "CANCELLED";
      const unread =
        (active && run === "SUCCEEDED") || run === "AWAITING_APPROVAL";
      const task: ScheduledTaskDetail & { unviewed_run_count: number } = {
        id: `dev-task-${i}`,
        name,
        prompt,
        ...settings,
        status,
        next_run_at: active ? next : null,
        next_runs: active ? [next] : [],
        last_run:
          run === null
            ? null
            : {
                id: `dev-run-${i}`,
                status: run,
                trigger_source:
                  run === "FAILED" || run === "QUEUED"
                    ? "MANUAL_RUN_NOW"
                    : "SCHEDULED",
                started_at: time(finished ? -4 - i : -0.02),
                finished_at: finished ? time(-3.98 - i) : null,
                chat_session_id: null,
                summary:
                  run === "FAILED"
                    ? "The source could not be reached."
                    : run === "SUCCEEDED"
                      ? "Review complete. Three items need follow-up."
                      : null,
                skip_reason:
                  run === "SKIPPED"
                    ? "Sign in to Northwind CRM to continue."
                    : null,
                error_class: run === "FAILED" ? "ConnectionError" : null,
                revision: 1,
                viewed_revision: unread ? null : 1,
              },
        unviewed_run_count: unread ? 1 : 0,
        integration_problems: problems,
        integrations: problems.flatMap(({ integration_id }) =>
          integration_id === null
            ? []
            : [
                {
                  integration_id,
                  action_settings: { default: "inherit" as const, actions: {} },
                },
              ]
        ),
        created_at: time(-120),
        updated_at: time(-12),
      };
      return workspace ? recordedTask(task, workspace, next) : task;
    }
  );
}
const bundledSkills = [
  {
    "interview-guide":
      "Start with the research goal. Write five open-ended questions and a follow-up for each.",
    synthesis:
      "Group interview quotes by theme. Record how many participants mentioned each theme and note conflicting evidence.",
  },
  {
    "review-diff":
      "Read the changed code and its callers. Report each defect with its location and a reproduction.",
    "triage-failures":
      "Group failing tests by error. Compare the first failing run against the last successful run.",
  },
  {
    draft:
      "Open with the new capability. Describe a concrete use case and the first step to try it.",
    proofread:
      "Check grammar, terminology and links. Return a corrected draft and highlight changes to meaning.",
    localize:
      "Translate the announcement for the target locale. Keep product names and code intact.",
  },
] as const;

function pluginNeed(
  state: NonNullable<SkillEditableDetail["plugin"]>["needs"][number]["state"],
  name: string
): NonNullable<SkillEditableDetail["plugin"]>["needs"][number] {
  const match = connections.find((item) => item.name === name);
  const supported = state !== "not_supported";
  return {
    kind: "mcp",
    name,
    url: match?.server_url ?? null,
    transport: supported ? "streamable_http" : "stdio",
    state,
    integration_id: match?.id ?? null,
    reason: supported ? match?.access.reason : "not_supported",
    can_set_up: false,
    can_set_up_personally: false,
    supported,
  };
}

type LibraryExample = [
  name: string,
  description: string,
  instructions: string,
  kind: SkillEditableDetail["kind"],
  policy: SkillEditableDetail["installation_policy"],
  children?: Record<string, string>,
  needs?: NonNullable<SkillEditableDetail["plugin"]>["needs"],
  entry?: (typeof marketplacePlugins)[number],
];
const library: LibraryExample[] = [
  [
    "release-notes",
    "Write a concise release announcement.",
    "Group changes by reader. Start with what each reader can do now. Link each item to its pull request.",
    "skill",
    "AVAILABLE",
  ],
  [
    "meeting-notes",
    "Convert a transcript into decisions and actions.",
    "List decisions first. For each action include the owner and due date. Put unresolved questions last.",
    "skill",
    "REQUIRED",
  ],
  [
    "data-quality",
    "Audit a CSV before analysis.",
    "Check missing values, duplicate identifiers, unexpected units and outliers. Report the affected rows.",
    "skill",
    "DEFAULT",
  ],
  [
    "Research desk",
    "Plan interviews and compare findings.",
    "Prepare an interview guide, then synthesize the results.",
    "plugin",
    "AVAILABLE",
    bundledSkills[0],
    [
      pluginNeed("connected", "Field notes"),
      pluginNeed("not_connected", "Studio files"),
    ],
  ],
  [
    "Engineering toolkit",
    "Review changes and triage test failures.",
    "Group failures by cause and identify the smallest reproduction.",
    "plugin",
    "REQUIRED",
    bundledSkills[1],
    [
      pluginNeed("connected", "Field notes"),
      pluginNeed("connected", "Atlas issues"),
    ],
  ],
  [
    "Editorial suite",
    "Draft, edit and localize product announcements.",
    "Use the product glossary and preserve code examples.",
    "plugin",
    "DEFAULT",
    bundledSkills[2],
  ],
  [
    "decision-log",
    "Record an architecture decision.",
    "Describe the options, the selected approach and its tradeoffs.",
    "skill",
    null,
  ],
  [
    "sensitive-data-check",
    "Check that a draft omits personal information.",
    "Identify email addresses, account numbers and other identifiers before publication.",
    "skill",
    "NOT_AVAILABLE",
  ],
  [
    "Travel planner",
    "Check upcoming trips against the team calendar.",
    "Compare travel dates and flag conflicts.",
    "plugin",
    null,
    {},
    [
      pluginNeed("not_available", "Drive search"),
      pluginNeed("not_added", "Travel portal"),
    ],
  ],
  [
    "Desktop archive",
    "Read documents from an archived desktop workspace.",
    "Find the document and report its last modification date.",
    "plugin",
    "NOT_AVAILABLE",
    {},
    [pluginNeed("not_supported", "Desktop archive")],
  ],
  ...marketplacePlugins.map(
    (entry): LibraryExample => [
      entry.name,
      entry.instructions,
      `# ${entry.name}\n\n${entry.instructions}\n\nSource: ${entry.marketplace.name}`,
      "plugin",
      entry.policy,
      { [entry.name]: entry.instructions },
      [],
      entry,
    ]
  ),
];

export const skills: SkillEditableDetail[] = library.map(
  (
    [
      name,
      description,
      instructions_markdown,
      kind,
      policy,
      children = {},
      needs = [],
      entry,
    ],
    i
  ) => {
    const marketplace = entry?.marketplace ?? null;
    const effective = policy ?? entry?.defaultPolicy;
    const personal = marketplace?.personal ?? policy === "AVAILABLE";
    const required = effective === "REQUIRED";
    const unavailable = effective === "NOT_AVAILABLE";
    const pending = !entry && policy === null;
    return {
      source: "custom",
      id: `00000000-0000-0000-0000-000019860${String(i).padStart(3, "0")}`,
      name,
      description,
      instructions_markdown,
      files: [],
      is_available: !unavailable,
      unavailable_reason: unavailable
        ? "Disabled in the organization library."
        : null,
      is_valid: true,
      is_personal: personal,
      enabled: required || personal || effective === "DEFAULT",
      can_toggle: false,
      installation_policy: policy,
      default_installation_policy: pending
        ? "AVAILABLE"
        : (entry?.defaultPolicy ?? null),
      can_delete: false,
      required_for_user: required,
      author_user_id: null,
      author_email: "team@example.com",
      owner: null,
      ownership_vacant: false,
      created_at: "2026-01-10T12:00:00Z",
      updated_at: "2026-02-02T12:00:00Z",
      user_shares: [],
      group_shares: pending
        ? [
            {
              group_id: 9860000250,
              group_name: "Product team",
              permission: "EDITOR",
            },
          ]
        : [],
      group_summaries: pending
        ? [
            {
              group_id: 9860000250,
              group_name: "Product team",
              permission: "EDITOR",
              installation_policy: null,
            },
          ]
        : [],
      public_permission: personal || pending ? null : "VIEWER",
      user_permission: marketplace
        ? "VIEWER"
        : personal
          ? "OWNER"
          : pending
            ? "EDITOR"
            : "VIEWER",
      member_visible: true,
      current_version_id: `dev-version-${i}`,
      current_version_number: 2,
      published_version_number: personal || pending ? null : 2,
      pending_version_number: pending ? 2 : null,
      denied_review:
        personal && !marketplace
          ? {
              version_number: 2,
              reason: "Include a worked example before publishing.",
            }
          : null,
      publish_action: !marketplace && (personal || pending) ? "review" : "off",
      kind,
      available_count: needs.filter((need) => need.state === "connected")
        .length,
      needed_count: needs.length,
      integration_ids: needs.flatMap((need) =>
        need.integration_id === null ? [] : [need.integration_id]
      ),
      plugin:
        kind === "plugin"
          ? {
              manifest: {
                name: name.toLowerCase().replace(/[^a-z0-9]+/g, "-"),
                description,
                version: "1.2.0",
                author: { name: "Studio", email: null, url: null },
                homepage: null,
                repository: marketplace?.repository ?? null,
                license: null,
                keywords: [],
                unused_parts: entry?.unused ?? [],
              },
              skills: Object.entries(children).map(([path, description]) => ({
                path: `skills/${path}`,
                name: path,
                description,
              })),
              needs,
              hooks:
                name === "Engineering toolkit"
                  ? [
                      {
                        event: "PreToolUse",
                        matcher: "Bash",
                        type: "command",
                        command: "printf 'Checking build inputs'",
                        arguments: null,
                        timeout_seconds: 5,
                        block_on_failure: true,
                        supported: true,
                        unsupported_reason: null,
                      },
                      {
                        event: "Notification",
                        matcher: null,
                        type: "prompt",
                        command: null,
                        arguments: null,
                        timeout_seconds: null,
                        block_on_failure: false,
                        supported: false,
                        unsupported_reason:
                          "Onyx does not run notification hooks.",
                      },
                    ]
                  : [],
            }
          : null,
      marketplace,
      content_locked: !!marketplace || required,
    };
  }
);

export const integrations: MemberIntegration[] = connections.map(
  (integration) => ({
    ...integration,
    used_by_plugins: skills
      .filter((skill) => skill.integration_ids.includes(integration.id))
      .map((skill) => skill.name),
  })
);
