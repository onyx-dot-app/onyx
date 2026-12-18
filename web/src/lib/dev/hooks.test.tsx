import { act, renderHook } from "@testing-library/react";
import { SWR_KEYS } from "@/lib/swr-keys";
import { fixtureResponse } from "./fixtureRoutes";
import { useExamples } from "./hooks";

afterEach(() => {
  jest.useRealTimers();
});

it("advances expired automation schedules without moving run history", async () => {
  jest.useFakeTimers({ now: new Date("2026-11-02T09:01:00Z") });
  const { result } = renderHook(() => useExamples("dev"));
  act(() => result.current.setEnabled(["automations"]));
  const before = result.current.data.automations;
  const alert = before.find((row) => row.name === "Alert monitor")!;
  expect(alert.next_run_at).toBe("2026-11-02T09:15:00.000Z");
  act(() => jest.advanceTimersByTime(15 * 60000));
  const current = result.current.rows.automations;
  expect(current).toEqual(result.current.data.automations);
  const detail = await fixtureResponse(
    SWR_KEYS.chatScheduledTask(alert.id),
    "GET"
  ).json();
  expect(detail.next_run_at).toBe("2026-11-02T09:30:00.000Z");
  expect(current).toContainEqual(
    expect.objectContaining({
      id: alert.id,
      next_run_at: detail.next_run_at,
      next_runs: detail.next_runs,
    })
  );
  expect(
    result.current.data.automations.map(({ id, last_run }) => ({
      id,
      last_run,
    }))
  ).toEqual(before.map(({ id, last_run }) => ({ id, last_run })));
});

it.each([false, true])(
  "projects pause and resume with a manual report %s",
  (manual) => {
    jest.useFakeTimers({ now: new Date("2026-11-02T08:59:00Z") });
    const record = (id: string, state: string) => ({
      scope: "automations" as const,
      id,
      state,
      title: id,
      category: "Automations",
      detail: "",
    });
    const run = {
      task_id: "dev-task-2",
      chat_session_id: "manual",
      summary: "report",
      started_at: "2026-11-02T07:00:00Z",
      finished_at: "2026-11-02T07:01:00Z",
    };
    const { result, rerender } = renderHook(
      (state: string) =>
        useExamples("dev", false, {
          profiles: { automations: "populated" },
          ids: {},
          revision: null,
          run_chats: { "dev-task-0": "digest" },
          records: [record("dev-task-0", state), record("dev-task-2", state)],
          runs: manual ? [run] : [],
          mock_chats: [],
          gallery: { ids: [], total: 0, kept: 0 },
        }),
      { initialProps: "Paused" }
    );
    const digest = () => result.current.data.automations[0]!;
    const recap = () => result.current.data.automations[2]!;
    expect(digest().last_run?.chat_session_id).toBe("digest");
    expect(digest().next_runs).toEqual([]);
    rerender("Ready");
    expect(digest().last_run?.chat_session_id).toBe("digest");
    expect(recap().last_run?.chat_session_id).toBe(manual ? "manual" : null);
    expect(recap().next_run_at).toBe("2026-11-02T09:00:00.000Z");
    expect(recap().next_runs).toEqual([recap().next_run_at]);
    act(() => jest.advanceTimersByTime(120000));
    expect(recap().next_run_at).toBe("2026-11-03T09:00:00.000Z");
    rerender("Paused");
    expect(recap().next_run_at).toBeNull();
    expect(recap().next_runs).toEqual([]);
  }
);
