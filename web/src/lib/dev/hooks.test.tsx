import { act, renderHook } from "@tests/setup/test-utils";
import { mockFetch } from "@tests/setup/integrationTestUtils";
import { SWR_KEYS } from "@/lib/swr-keys";
import { useWorkspace } from "./workspace";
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
    persona_id: null,
    model_configuration_id: null,
    model_name: null,
    status: "PAUSED",
    next_run_at: "2026-11-02T09:00:00Z",
    next_runs: ["2026-11-02T09:00:00Z"],
    pending_dispatch_at: "2026-11-02T09:00:00Z",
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
    (workspace: WorkspaceSeedState) => useExamples({ id: "dev", workspace }),
    { initialProps: state }
  );
  expect(result.current.automations).toBe(state.automations);
  rerender({ ...state, profiles: {}, automations: [] });
  expect(result.current.automations).toBeUndefined();
});

it("refreshes a due schedule despite intervening renders and stops after clear", async () => {
  jest.useFakeTimers();
  const workspace = jest
    .fn()
    .mockReturnValueOnce({
      automations: [
        { next_run_at: new Date(Date.now() + 30_000).toISOString() },
      ],
    })
    .mockReturnValue({ automations: [] });
  const fetch = mockFetch({ [SWR_KEYS.devWorkspace]: workspace });
  try {
    const { result, rerender } = renderHook(() => useWorkspace("member"));
    await act(async () => {
      await jest.advanceTimersByTimeAsync(20_000);
    });
    expect(result.current.data?.automations).toHaveLength(1);
    rerender();
    await act(async () => {
      await jest.advanceTimersByTimeAsync(10_000);
    });
    expect(workspace).toHaveBeenCalledTimes(2);
    await act(async () => {
      await jest.advanceTimersByTimeAsync(60_000);
    });
    expect(workspace).toHaveBeenCalledTimes(2);
  } finally {
    fetch.mockRestore();
    jest.useRealTimers();
  }
});
