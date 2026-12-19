import { renderHook } from "@testing-library/react";
import useDeadline from "@opal/hooks/useDeadline";

const DAY_MS = 24 * 60 * 60 * 1000;

beforeEach(() => jest.useFakeTimers());
afterEach(() => jest.useRealTimers());

it("waits 30 days without an early call, then calls one time", () => {
  const onDue = jest.fn();
  renderHook(() => useDeadline(Date.now() + 30 * DAY_MS, onDue));

  jest.advanceTimersByTime(30 * DAY_MS - 1000);
  expect(onDue).not.toHaveBeenCalled();

  jest.advanceTimersByTime(2000);
  expect(onDue).toHaveBeenCalledTimes(1);
  jest.advanceTimersByTime(30 * DAY_MS);
  expect(onDue).toHaveBeenCalledTimes(1);
});

it("calls a passed deadline soon after mount", () => {
  const onDue = jest.fn();
  renderHook(() => useDeadline(Date.now() - 1000, onDue));

  jest.advanceTimersByTime(1);
  expect(onDue).toHaveBeenCalledTimes(1);
});

it("cancels the wait on unmount and on a null deadline", () => {
  const onDue = jest.fn();
  const { rerender, unmount } = renderHook(
    ({ deadline }: { deadline: number | null }) => useDeadline(deadline, onDue),
    { initialProps: { deadline: Date.now() + 1000 } }
  );
  rerender({ deadline: null });
  jest.advanceTimersByTime(2000);
  unmount();
  expect(onDue).not.toHaveBeenCalled();
});
