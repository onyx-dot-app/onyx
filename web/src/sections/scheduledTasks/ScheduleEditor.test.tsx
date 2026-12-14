import { useState } from "react";
import { render, screen, setupUser } from "@tests/setup/test-utils";
import ScheduleEditor from "@/sections/scheduledTasks/ScheduleEditor";
import type { EditorMode, EditorPayload } from "@/lib/scheduledTasks/taskTypes";

function Editor({
  mode: startMode,
  payload: startPayload,
}: {
  mode: EditorMode;
  payload: EditorPayload;
}) {
  const [mode, setMode] = useState(startMode);
  const [payload, setPayload] = useState(startPayload);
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
    "(America/Los_Angeles)"
  );
  await pick(user, "Cron expression");
  expect(screen.getByTestId("schedule-summary")).toHaveTextContent(
    "(America/Los_Angeles)"
  );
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
