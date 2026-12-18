import { renderHook } from "@testing-library/react";
import type { DemoAutomation, WorkspaceSeedState } from "@onyx-ai/shared/api";
import { useExamples } from "./hooks";

it("renders the workspace automation schedule without recalculating it in the browser", () => {
  const task: DemoAutomation = {
    id: "dev-task-0",
    name: "Daily review",
    prompt: "Review recent changes",
    created_at: "2026-11-01T09:00:00Z",
    updated_at: "2026-11-01T09:00:00Z",
    human_readable_schedule: "Every day",
    rrule: "DTSTART:20261101T090000\nRRULE:FREQ=DAILY",
    timezone: "UTC",
    cron_expression: "0 9 * * *",
    editor_mode: "daily_weekly",
    editor_state: null,
    status: "PAUSED",
    next_run_at: "2026-11-02T09:00:00Z",
    next_runs: ["2026-11-02T09:00:00Z"],
    integration_problems: [],
    integrations: [],
    unviewed_run_count: 0,
    last_run: null,
    history: [],
  };
  const state: WorkspaceSeedState = {
    profiles: { automations: "populated" },
    revision: null,
    ids: { automations: [task.id] },
    automations: [task],
    runs: [],
    run_chats: {},
    records: [],
    mock_chats: [],
    gallery: { ids: [], total: 0, kept: 0 },
  };
  const { result, rerender } = renderHook(
    (workspace: WorkspaceSeedState) => useExamples("dev", false, workspace),
    { initialProps: state }
  );
  expect(result.current.rows.automations).toBe(state.automations);
  rerender({ ...state, profiles: {}, automations: [] });
  expect(result.current.rows.automations).toBeUndefined();
});
