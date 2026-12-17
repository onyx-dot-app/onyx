import type { FullAgent } from "@/lib/agents/types";
import type { ScheduledTaskDetail } from "@/lib/scheduledTasks/types";
import type { MemberIntegration } from "@/lib/integrations/types";
import type { SkillEditableDetail } from "@/lib/skills/types";

export const agents: FullAgent[] = [
  [
    "Release editor",
    "Turn merged changes into release notes for customers.",
    "Write release notes for this sprint.",
  ],
  [
    "Research librarian",
    "Compare sources, highlight disagreement and cite every claim.",
    "What did we learn from the last five interviews?",
  ],
  [
    "SQL reviewer",
    "Review analytics queries for joins, missing values and cost.",
    "Help me validate a retention query.",
  ],
  [
    "Incident coordinator",
    "Summarize incident updates into a timeline and assign next steps.",
    "Prepare the handoff for the next shift.",
  ],
].map(([name = "", description = "", prompt = ""], i) => ({
  id: 9860000100 + i,
  name,
  description,
  starter_messages: [{ name: "Get started", message: prompt }],
  tools: [],
  document_sets: [],
  is_public: i !== 1,
  is_listed: true,
  is_featured: i === 0,
  display_priority: null,
  builtin_persona: false,
  owner: null,
  owner_group: null,
  user_permission: i === 1 ? "OWNER" : "VIEWER",
  user_file_ids: [],
  groups: [],
  users: [],
  system_prompt: description,
  task_prompt: prompt,
  datetime_aware: true,
  replace_base_system_prompt: false,
  search_start_date: null,
  permissions: {},
  user_shares: [],
  group_shares: [],
  public_permission: "VIEWER",
  sharing_status: i === 1 ? "PRIVATE" : "PUBLIC",
  admin_count: 1,
  ownership_vacant: false,
  integrations: [],
  labels: [
    {
      id: 9860000200 + i,
      name: ["Writing", "Research", "Data", "Operations"][i] ?? "",
    },
  ],
}));

export function automations(
  now: number
): (ScheduledTaskDetail & { unviewed_run_count: number })[] {
  const time = (hours: number) => new Date(now + hours * 3600000).toISOString();
  return [
    [
      "Morning digest",
      "Summarize overnight activity and list urgent follow-ups.",
    ],
    [
      "Weekly pipeline review",
      "Compare open deals against last Monday and flag changes.",
    ],
    [
      "Support queue recap",
      "Group new tickets by severity and highlight owners.",
    ],
    [
      "Launch retrospective",
      "Collect launch feedback and summarize open questions.",
    ],
    [
      "Design handoff",
      "List new review requests with links to the latest drafts.",
    ],
  ].map(([name = "", prompt = ""], i) => {
    const scheduled = i !== 2 && i !== 3;
    const date = new Date(now);
    date.setUTCHours(9, 0, 0, 0);
    if (date.getTime() <= now) date.setUTCDate(date.getUTCDate() + 1);
    if (i === 1)
      date.setUTCDate(date.getUTCDate() + ((8 - date.getUTCDay()) % 7));
    const next = date.toISOString();
    return {
      id: `dev-task-${i}`,
      name,
      prompt,
      human_readable_schedule:
        i === 1 ? "Mondays at 09:00" : "Every day at 09:00",
      rrule:
        "DTSTART:20260105T090000\nRRULE:" +
        (i === 1 ? "FREQ=WEEKLY;BYDAY=MO" : "FREQ=DAILY"),
      timezone: "UTC",
      cron_expression: null,
      editor_mode: "daily_weekly",
      editor_state: {
        mode: "daily_weekly",
        payload: {
          time_of_day: "09:00",
          weekdays: i === 1 ? [1] : [0, 1, 2, 3, 4, 5, 6],
        },
      },
      status: i === 2 ? "PAUSED" : i === 3 ? "COMPLETED" : "ACTIVE",
      next_run_at: scheduled ? next : null,
      next_runs: scheduled ? [next] : [],
      last_run:
        i === 4
          ? null
          : {
              id: `dev-run-${i}`,
              status: i === 1 ? "FAILED" : "SUCCEEDED",
              trigger_source: "SCHEDULED",
              started_at: time(-4 - i),
              finished_at: time(-3.98 - i),
              chat_session_id: null,
              summary:
                i === 1
                  ? "The source could not be reached."
                  : "Review complete. Three items need follow-up.",
              skip_reason: null,
              error_class: i === 1 ? "ConnectionError" : null,
              revision: 1,
              viewed_revision: i === 0 ? null : 1,
            },
      unviewed_run_count: i === 0 ? 1 : 0,
      integration_problems: [],
      integrations: [],
      created_at: time(-120),
      updated_at: time(-12),
    };
  });
}

export const integrations: MemberIntegration[] = [
  ["Atlas issues", "Search issues, milestones, and release dates."],
  ["Studio files", "Browse designs and review comments."],
  ["Field notes", "Find interview recordings and transcripts."],
  ["Northwind CRM", "Look up accounts, contacts, and sales opportunities."],
].map(([name = "", description = ""], i) => {
  const state = i % 2 === 0 ? "connected" : "not_connected";
  return {
    id: 9860000300 + i,
    kind: "mcp",
    shape: "mcp_server",
    name,
    description,
    auth_mode: i === 2 ? "shared" : "individual",
    auth_method: "oauth2",
    credential_fields: [],
    status: { state, reason: null, uses_organization_connection: i === 2 },
    access: {
      state,
      reason: null,
      message: null,
      required: false,
      installation_policy: "AVAILABLE",
      user_choice: i !== 2,
      user_enabled: i !== 2,
      can_manage: false,
    },
    users_can_save_always_allow: false,
    credential_values: {},
    server_url: "https://example.invalid/mcp",
    catalog_key: null,
    products: [],
    created_by_you: false,
    private_to_you: false,
    used_by_plugins: [],
  };
});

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

export const skills: SkillEditableDetail[] = [
  [
    "release-notes",
    "Write a concise release announcement.",
    "Group changes by reader. Start with what each reader can do now. Link each item to its pull request.",
  ],
  [
    "meeting-notes",
    "Convert a transcript into decisions and actions.",
    "List decisions first. For each action include the owner and due date. Put unresolved questions last.",
  ],
  [
    "data-quality",
    "Audit a CSV before analysis.",
    "Check missing values, duplicate identifiers, unexpected units and outliers. Report the affected rows.",
  ],
  [
    "Research desk",
    "Plan interviews and compare findings.",
    "Prepare an interview guide, then synthesize the results.",
  ],
  [
    "Engineering toolkit",
    "Review changes and triage test failures.",
    "Group failures by cause and identify the smallest reproduction.",
  ],
  [
    "Editorial suite",
    "Draft, edit and localize product announcements.",
    "Use the product glossary and preserve code examples.",
  ],
].map(([name = "", description = "", instructions_markdown = ""], i) => {
  const plugin = i >= 3;
  const children = Object.entries(bundledSkills[i - 3] ?? {});
  return {
    source: "custom",
    id: `00000000-0000-0000-0000-00001986000${i}`,
    name,
    description,
    instructions_markdown,
    files: [],
    is_available: true,
    unavailable_reason: null,
    is_valid: true,
    is_personal: i % 3 === 0,
    enabled: i % 3 !== 2,
    can_toggle: false,
    installation_policy: "AVAILABLE",
    default_installation_policy: null,
    can_delete: false,
    required_for_user: false,
    author_user_id: null,
    author_email: "team@example.com",
    owner: null,
    ownership_vacant: false,
    created_at: "2026-01-10T12:00:00Z",
    updated_at: "2026-02-02T12:00:00Z",
    user_shares: [],
    group_shares: [],
    group_summaries: [],
    public_permission: i % 3 === 0 ? null : "VIEWER",
    user_permission: "VIEWER",
    member_visible: true,
    current_version_id: `dev-version-${i}`,
    current_version_number: 2,
    published_version_number: i % 3 === 0 ? null : 2,
    pending_version_number: null,
    denied_review: null,
    publish_action: "off",
    kind: plugin ? "plugin" : "skill",
    available_count: 0,
    needed_count: 0,
    integration_ids: [],
    plugin: plugin
      ? {
          manifest: {
            name,
            description,
            version: "1.2.0",
            author: { name: "Studio", email: null, url: null },
            homepage: null,
            repository: null,
            license: null,
            keywords: [],
            unused_parts: [],
          },
          skills: children.map(([path, description]) => ({
            path,
            name: path,
            description,
          })),
          needs: [],
          hooks: [],
        }
      : null,
    marketplace: null,
    content_locked: false,
  };
});
