import { useState } from "react";
import {
  act,
  render,
  screen,
  setupUser,
  waitFor,
} from "@tests/setup/test-utils";
import ScheduleEditor from "@/sections/scheduledTasks/ScheduleEditor";
import { previewSchedule } from "@/lib/scheduledTasks/svc";
import { useSchedulePreview } from "@/lib/scheduledTasks/hooks";
import type { EditorMode, EditorPayload } from "@/lib/scheduledTasks/taskTypes";

jest.mock("@/lib/scheduledTasks/svc", () => ({
  previewSchedule: jest.fn(),
}));

function runs(next_runs: string[]) {
  return {
    human_readable_schedule: null,
    next_runs,
    error: null,
    min_interval_minutes: 0,
  };
}

beforeEach(() => {
  // No answer yet: the summary words the schedule.
  jest
    .mocked(previewSchedule)
    .mockReset()
    .mockReturnValue(new Promise(() => {}));
});

function Editor({
  mode: startMode,
  payload: startPayload,
}: {
  mode: EditorMode;
  payload: EditorPayload;
}) {
  const [mode, setMode] = useState(startMode);
  const [payload, setPayload] = useState(startPayload);
  // The form checks the schedule as it is, as `TaskForm` does.
  const preview = useSchedulePreview({
    editor_mode: mode,
    editor_payload: payload,
    timezone: "America/Los_Angeles",
  });
  return (
    <>
      <ScheduleEditor
        mode={mode}
        payload={payload}
        onChange={(nextMode, next) => {
          setMode(nextMode);
          setPayload(next);
        }}
        allowAdvanced
        timeZone="America/Los_Angeles"
        preview={preview}
      />
      <output data-testid="schedule">
        {JSON.stringify({ mode, payload })}
      </output>
    </>
  );
}

const WEEKDAYS = { time_of_day: "09:00", weekdays: [1, 2, 3, 4, 5] };
const frequency = () => screen.getByRole("combobox", { name: "Frequency" });
const schedule = () =>
  JSON.parse(screen.getByTestId("schedule").textContent ?? "{}");

async function pick(user: ReturnType<typeof setupUser>, option: string) {
  await user.click(frequency());
  await user.click(await screen.findByRole("option", { name: option }));
}

it("shows the preset of a stored schedule and sums it up with its time zone", async () => {
  const user = setupUser();
  render(<Editor mode="daily_weekly" payload={WEEKDAYS} />);

  expect(frequency()).toHaveValue("Every weekday");
  expect(screen.queryByRole("group", { name: "Days" })).not.toBeInTheDocument();
  expect(screen.getByTestId("schedule-summary")).toHaveTextContent(
    /Mon, Tue, Wed, Thu, and Fri at 9:00\sAM/
  );
  expect(screen.getByText("Times are in America/Los_Angeles.")).toBeVisible();
  await pick(user, "Cron expression");
  expect(screen.getByText("Times are in America/Los_Angeles.")).toBeVisible();
});

it("shows the next runs that the server gives for the schedule", async () => {
  jest
    .mocked(previewSchedule)
    .mockResolvedValue(runs(["2099-12-18T17:00:00Z", "2099-12-21T17:00:00Z"]));
  render(<Editor mode="daily_weekly" payload={WEEKDAYS} />);

  expect(
    await screen.findByText(/^Next runs: Dec 18, 2099, 9:00\sAM · Dec 21/)
  ).toBeVisible();
  expect(previewSchedule).toHaveBeenCalledWith({
    editor_mode: "daily_weekly",
    editor_payload: WEEKDAYS,
    timezone: "America/Los_Angeles",
  });
});

it("keeps On chosen days when the chosen days are the weekdays", async () => {
  const user = setupUser();
  render(
    <Editor
      mode="daily_weekly"
      payload={{ time_of_day: "09:00", weekdays: [1] }}
    />
  );
  expect(frequency()).toHaveValue("On chosen days");

  for (const day of [2, 3, 4, 5])
    await user.click(screen.getByTestId(`weekday-${day}`));

  expect(schedule().payload.weekdays).toEqual([1, 2, 3, 4, 5]);
  expect(screen.getByRole("group", { name: "Days" })).toBeInTheDocument();
});

it.each<[string, EditorMode, EditorPayload, string[], string]>([
  [
    "fills in the cron of a weekly time",
    "daily_weekly",
    WEEKDAYS,
    [],
    "0 9 * * 1,2,3,4,5",
  ],
  [
    "leaves the cron empty for an interval, which has no cron form",
    "interval",
    { unit: "minutes", every: 45 },
    [],
    "",
  ],
  [
    "keeps a cron the user had across presets",
    "advanced",
    { cron: "0 9 1 * *" },
    ["Every day"],
    "0 9 1 * *",
  ],
  [
    "remembers a cron filled in from a weekly time",
    "daily_weekly",
    { time_of_day: "09:00", weekdays: [1] },
    ["Cron expression", "Every hour"],
    "0 9 * * 1",
  ],
])("%s", async (_, mode, payload, presets, cron) => {
  const user = setupUser();
  render(<Editor mode={mode} payload={payload} />);
  for (const preset of [...presets, "Cron expression"])
    await pick(user, preset);
  expect(screen.getByRole("textbox", { name: "Cron Expression" })).toHaveValue(
    cron
  );
});

it("keeps a custom interval and the time when the user switches presets and back", async () => {
  const user = setupUser();
  render(<Editor mode="interval" payload={{ unit: "minutes", every: 15 }} />);
  expect(frequency()).toHaveValue("Custom interval");

  await pick(user, "Every day");
  expect(schedule().payload).toEqual({
    time_of_day: "09:00",
    weekdays: [0, 1, 2, 3, 4, 5, 6],
  });
  await pick(user, "Every hour");
  expect(schedule().payload).toEqual({ unit: "hours", every: 1 });
  await pick(user, "Custom interval");
  expect(schedule()).toEqual({
    mode: "interval",
    payload: { unit: "minutes", every: 15 },
  });
});

it("shows an error in the place of the summary", () => {
  render(
    <ScheduleEditor
      mode="advanced"
      payload={{ cron: "0 9" }}
      onChange={() => {}}
      error="Cron must have exactly 5 fields."
      allowAdvanced
      timeZone="UTC"
    />
  );

  const summary = screen.getByTestId("schedule-summary");
  expect(summary).toHaveTextContent("Cron must have exactly 5 fields.");
  expect(screen.getByRole("alert")).toContainElement(summary);
});

it("drops the time of day when a day interval changes to hours", async () => {
  const user = setupUser();
  render(
    <Editor
      mode="interval"
      payload={{ unit: "days", every: 2, time_of_day: "" }}
    />
  );
  await user.click(screen.getByRole("combobox", { name: "Unit" }));
  await user.click(await screen.findByRole("option", { name: "hours" }));

  expect(schedule().payload).toEqual({ unit: "hours", every: 2 });
});

it("shows the saved next runs, not a preview, while the schedule is unchanged", async () => {
  render(
    <ScheduleEditor
      mode="interval"
      payload={{ every: 2, unit: "hours" }}
      onChange={() => {}}
      timeZone="UTC"
      savedRuns={["2099-12-18T11:15:00Z", "2099-12-18T13:15:00Z"]}
    />
  );

  expect(
    await screen.findByText(/^Next runs: Dec 18, 2099, 11:15\sAM · Dec 18/)
  ).toBeVisible();
  expect(previewSchedule).not.toHaveBeenCalled();
});

it("says that the runs of a new interval hold for a save now", async () => {
  jest
    .mocked(previewSchedule)
    .mockResolvedValue(runs(["2099-12-18T17:00:00Z", "2099-12-18T19:00:00Z"]));
  render(<Editor mode="interval" payload={{ every: 2, unit: "hours" }} />);

  expect(
    await screen.findByText(/^Next runs if you save now: Dec 18, 2099/)
  ).toBeVisible();
});

it("shows a cron that has no words as typed while its runs load", () => {
  render(<Editor mode="advanced" payload={{ cron: "*/15 9-17 * * 1-5" }} />);

  expect(screen.getByTestId("schedule-summary")).toHaveTextContent(
    "*/15 9-17 * * 1-5"
  );
});

it("hides the runs of the earlier schedule while the new one loads", async () => {
  const user = setupUser();
  jest
    .mocked(previewSchedule)
    .mockResolvedValueOnce(runs(["2099-12-18T17:00:00Z"]))
    .mockReturnValue(new Promise(() => {}));
  // The app's SWR deduplicates requests for two seconds.
  render(<Editor mode="daily_weekly" payload={WEEKDAYS} />, {
    swrConfig: { dedupingInterval: 2000 },
  });
  await screen.findByText(/^Next runs: Dec 18, 2099/);

  await pick(user, "Cron expression");

  expect(screen.getByTestId("schedule-summary")).not.toHaveTextContent(
    "Next runs"
  );
});

it("does not show cached runs again until a new answer comes", async () => {
  const user = setupUser();
  jest
    .mocked(previewSchedule)
    .mockResolvedValueOnce(runs(["2099-12-18T17:00:00Z"]))
    .mockReturnValue(new Promise(() => {}));
  // The app's SWR deduplicates requests for two seconds.
  render(<Editor mode="daily_weekly" payload={WEEKDAYS} />, {
    swrConfig: { dedupingInterval: 2000 },
  });
  await screen.findByText(/^Next runs: Dec 18, 2099/);

  await pick(user, "Cron expression");
  await waitFor(() => expect(previewSchedule).toHaveBeenCalledTimes(2));
  await pick(user, "Every weekday");

  expect(schedule()).toEqual({ mode: "daily_weekly", payload: WEEKDAYS });
  // The weekday answer is in the cache; a new request checks it again.
  await waitFor(() => expect(previewSchedule).toHaveBeenCalledTimes(3));
  expect(screen.getByTestId("schedule-summary")).not.toHaveTextContent(
    "Next runs"
  );
});

it("shows no next runs for a paused task", () => {
  render(
    <ScheduleEditor
      mode="daily_weekly"
      payload={WEEKDAYS}
      onChange={() => {}}
      timeZone="UTC"
      savedRuns={["2099-01-01T09:00:00Z"]}
      paused
    />
  );

  expect(screen.getByTestId("schedule-summary")).not.toHaveTextContent(
    "Next runs"
  );
  expect(previewSchedule).not.toHaveBeenCalled();
});

it("does not show a cached answer from before the editor opened", async () => {
  jest
    .mocked(previewSchedule)
    .mockResolvedValueOnce(runs(["2099-12-18T17:00:00Z"]))
    .mockReturnValue(new Promise(() => {}));
  // The two editors share one SWR cache, as in the app.
  const cache = new Map();
  const swrConfig = { provider: () => cache };
  const first = render(<Editor mode="daily_weekly" payload={WEEKDAYS} />, {
    swrConfig,
  });
  await screen.findByText(/^Next runs: Dec 18, 2099/);
  first.unmount();

  render(<Editor mode="daily_weekly" payload={WEEKDAYS} />, { swrConfig });

  await waitFor(() => expect(previewSchedule).toHaveBeenCalledTimes(2));
  expect(screen.getByTestId("schedule-summary")).not.toHaveTextContent(
    "Next runs"
  );
});

it("shows a saved schedule in words when its runs are not known", () => {
  render(
    <ScheduleEditor
      mode="daily_weekly"
      payload={WEEKDAYS}
      onChange={() => {}}
      timeZone="UTC"
      savedRuns={null}
    />
  );

  expect(screen.getByTestId("schedule-summary")).toHaveTextContent(
    /Mon, Tue, Wed, Thu, and Fri at 9:00\sAM/
  );
  expect(previewSchedule).not.toHaveBeenCalled();
});

it("asks again when the first previewed run passes", async () => {
  jest
    .mocked(previewSchedule)
    .mockResolvedValueOnce(runs([new Date(Date.now() + 500).toISOString()]))
    .mockReturnValue(new Promise(() => {}));
  render(<Editor mode="daily_weekly" payload={WEEKDAYS} />);
  await screen.findByText(/^Next runs: /);

  await waitFor(() => expect(previewSchedule).toHaveBeenCalledTimes(2));
  expect(screen.getByTestId("schedule-summary")).not.toHaveTextContent(
    "Next runs"
  );
});

it("waits before asking again when the server returns a run already in the past on the browser clock", async () => {
  jest.useFakeTimers();
  try {
    const pastRun = new Date(Date.now() - 5000).toISOString();
    jest.mocked(previewSchedule).mockResolvedValue(runs([pastRun]));
    render(<Editor mode="daily_weekly" payload={WEEKDAYS} />);

    // Flush the initial preview promise without advancing the retry delay.
    await act(async () => {
      await Promise.resolve();
    });
    expect(previewSchedule).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("schedule-summary")).toHaveTextContent(
      /^Next runs: /
    );

    // Must not tight-loop on clock skew.
    await act(async () => {
      jest.advanceTimersByTime(10_000);
      await Promise.resolve();
    });
    expect(previewSchedule).toHaveBeenCalledTimes(1);

    // Asks again once the retry delay has passed.
    await act(async () => {
      jest.advanceTimersByTime(20_000);
      await Promise.resolve();
    });
    expect(previewSchedule).toHaveBeenCalledTimes(2);
  } finally {
    jest.useRealTimers();
  }
});

it("offers no interval under the server's minimum", async () => {
  const user = setupUser();
  render(
    <ScheduleEditor
      mode="interval"
      payload={{ unit: "hours", every: 3 }}
      onChange={() => {}}
      timeZone="UTC"
      minIntervalMinutes={120}
    />
  );

  expect(screen.getByTestId("interval-minimum")).toHaveTextContent(
    "Automations run at most once every 2 hours."
  );
  expect(screen.getByTestId("interval-every")).toHaveAttribute("min", "2");
  await user.click(frequency());
  expect(
    screen.queryByRole("option", { name: "Every hour" })
  ).not.toBeInTheDocument();
  await user.keyboard("{Escape}");
  await user.click(screen.getByRole("combobox", { name: "Unit" }));
  expect(
    screen.queryByRole("option", { name: "minutes" })
  ).not.toBeInTheDocument();
});

it("shows the reason that the server refuses the schedule", () => {
  const reason = "The day of week field '8' is not valid. Use 0-7 or SUN-SAT.";
  render(
    <ScheduleEditor
      mode="advanced"
      payload={{ cron: "0 9 * * 8" }}
      onChange={() => {}}
      allowAdvanced
      timeZone="UTC"
      preview={{
        human_readable_schedule: null,
        next_runs: [],
        error: reason,
        min_interval_minutes: 60,
      }}
    />
  );

  expect(screen.getByRole("alert")).toHaveTextContent(reason);
  expect(screen.queryByText("Times are in UTC.")).not.toBeInTheDocument();
});

it("shows a cron in the server's words", () => {
  render(
    <ScheduleEditor
      mode="advanced"
      payload={{ cron: "30 8 1 * *" }}
      onChange={() => {}}
      allowAdvanced
      timeZone="UTC"
      preview={{
        human_readable_schedule: "Every month on day 1 at 8:30 AM",
        next_runs: [],
        error: null,
        min_interval_minutes: 60,
      }}
    />
  );

  expect(screen.getByTestId("schedule-summary")).toHaveTextContent(
    "Every month on day 1 at 8:30 AM"
  );
});
