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
