import { agents, automations, integrations, skills } from "./catalogExamples";
import { INTEGRATION_STATE_REASONS } from "@/lib/integrations/types";

it("covers every agent access level with each sharing status that permits it", () => {
  for (const visibility of ["PUBLIC", "SHARED", "PRIVATE"]) {
    const rows = agents.filter((agent) => agent.sharing_status === visibility);
    expect(new Set(rows.map((agent) => agent.user_permission))).toEqual(
      new Set(
        visibility === "PRIVATE" ? ["OWNER"] : ["VIEWER", "EDITOR", "OWNER"]
      )
    );
    for (const agent of rows) {
      expect(agent.is_public).toBe(visibility === "PUBLIC");
      expect(agent.group_shares.length > 0).toBe(visibility === "SHARED");
    }
  }
});

it.each([
  "2026-03-01T08:59:59Z",
  "2026-03-02T09:00:00Z",
  "2026-12-31T23:59:59Z",
])("covers task and run states with future schedules at %s", (date) => {
  const now = Date.parse(date);
  const tasks = automations(now);
  expect(new Set(tasks.map((t) => t.status))).toEqual(
    new Set(["ACTIVE", "PAUSED", "COMPLETED"])
  );
  expect(new Set(tasks.map((t) => t.last_run?.status))).toEqual(
    new Set([
      undefined,
      "SUCCEEDED",
      "RUNNING",
      "QUEUED",
      "FAILED",
      "CANCELLED",
      "AWAITING_APPROVAL",
      "SKIPPED",
    ])
  );
  expect(new Set(tasks.map((t) => t.last_run?.trigger_source))).toEqual(
    new Set([undefined, "SCHEDULED", "MANUAL_RUN_NOW"])
  );
  expect(new Set(tasks.map((t) => t.editor_state?.mode))).toEqual(
    new Set([undefined, "advanced", "interval", "daily_weekly"])
  );
  expect(
    new Set(tasks.flatMap((t) => t.integration_problems.map((p) => p.kind)))
  ).toEqual(new Set(["no_access", "removed", "needs_admin", "needs_sign_in"]));
  for (const task of tasks) {
    if (task.status === "ACTIVE") {
      expect(Date.parse(task.next_run_at!)).toBeGreaterThan(now);
      expect(task.next_runs[0]).toBe(task.next_run_at);
    } else {
      expect(task.next_run_at).toBeNull();
      expect(task.next_runs).toEqual([]);
    }
    if (task.last_run) {
      expect(task.last_run.finished_at === null).toBe(
        ["RUNNING", "QUEUED", "AWAITING_APPROVAL"].includes(
          task.last_run.status
        )
      );
    }
  }
});

it("covers member connection reasons, integration shapes and authentication options", () => {
  const memberReasons = INTEGRATION_STATE_REASONS.filter(
    (reason) =>
      ![
        "tools_not_loaded",
        "needs_own_client",
        "not_supported",
        "product_off",
      ].includes(reason)
  );
  expect(new Set(integrations.map((item) => item.access.reason))).toEqual(
    new Set([null, ...memberReasons])
  );
  expect(new Set(integrations.map((item) => item.access.state))).toEqual(
    new Set(["not_available", "not_connected", "connected"])
  );
  expect(new Set(integrations.map((item) => item.shape))).toEqual(
    new Set(["mcp_server", "openapi", "graphql"])
  );
  expect(new Set(integrations.map((item) => item.auth_mode))).toEqual(
    new Set(["none", "individual", "shared"])
  );
  expect(new Set(integrations.map((item) => item.auth_method))).toEqual(
    new Set([
      null,
      "api_key",
      "oauth2",
      "onyx_login",
      "managed",
      "client_credentials",
    ])
  );
});

it.each(["skill", "plugin"])(
  "covers %s installation and review states",
  (kind) => {
    const rows = skills.filter((item) => item.kind === kind);
    expect(new Set(rows.map((item) => item.installation_policy))).toEqual(
      new Set([null, "AVAILABLE", "DEFAULT", "NOT_AVAILABLE", "REQUIRED"])
    );
    expect(
      rows.find((item) => item.installation_policy === "DEFAULT")
    ).toMatchObject({ enabled: true, can_toggle: false });
    expect(rows.some((item) => item.pending_version_number)).toBe(true);
    expect(rows.some((item) => item.denied_review)).toBe(true);
    expect(rows.some((item) => item.published_version_number)).toBe(true);
  }
);

it("covers each plugin connection state and links needs to the right integration", () => {
  const needs = skills.flatMap((item) => item.plugin?.needs ?? []);
  expect(new Set(needs.map((need) => need.state))).toEqual(
    new Set([
      "connected",
      "not_connected",
      "not_available",
      "not_added",
      "not_supported",
    ])
  );
  for (const need of needs) {
    if (need.integration_id !== null) {
      expect(
        integrations.find((item) => item.id === need.integration_id)
      ).toMatchObject({ name: need.name, access: { state: need.state } });
    }
  }
});

it("keeps the schedule separate from the outcome of the last run", () => {
  const now = Date.parse("2026-11-02T08:59:00Z");
  const workspace = {
    profiles: { automations: "populated" as const },
    revision: null,
    ids: {},
    run_chats: {},
    runs: [],
    mock_chats: [],
    gallery: { ids: [], total: 0, kept: 0 },
    records: [
      {
        scope: "automations" as const,
        category: "Automations",
        id: "dev-task-8",
        title: "Backlog cleanup",
        detail: "Review the backlog.",
        state: "Cancelled",
      },
    ],
  };
  expect(automations(now, workspace)[8]).toMatchObject({
    status: "PAUSED",
    next_run_at: null,
    last_run: { status: "CANCELLED" },
  });
  workspace.records[0]!.state = "Ready";
  expect(
    automations(now, {
      ...workspace,
      profiles: { automations: "degraded" },
    })[8]
  ).toMatchObject({
    status: "ACTIVE",
    last_run: { status: "FAILED" },
  });
});
