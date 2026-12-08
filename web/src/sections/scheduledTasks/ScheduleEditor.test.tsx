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
    <ScheduleEditor
      mode={mode}
      onModeChange={setMode}
      payload={payload}
      onPayloadChange={setPayload}
      allowAdvanced
      timeZone="America/Los_Angeles"
    />
  );
}

it("names the time zone of the times", async () => {
  const user = setupUser();
  render(
    <Editor
      mode="daily_weekly"
      payload={{ time_of_day: "09:00", weekdays: [1] }}
    />
  );

  expect(
    screen.getByText("Times use the America/Los_Angeles time zone.")
  ).toBeInTheDocument();
  await user.click(screen.getByRole("tab", { name: "Advanced" }));
  expect(
    screen.getByText(
      /The expression runs in the America\/Los_Angeles time zone\./
    )
  ).toBeInTheDocument();
});

it("fills in the cron of a weekly time on the advanced tab", async () => {
  const user = setupUser();
  render(
    <Editor
      mode="daily_weekly"
      payload={{ time_of_day: "09:00", weekdays: [1, 2, 3, 4, 5] }}
    />
  );

  await user.click(screen.getByRole("tab", { name: "Advanced" }));

  expect(screen.getByRole("textbox", { name: "Cron Expression" })).toHaveValue(
    "0 9 * * 1,2,3,4,5"
  );
});

it("leaves the cron empty for an interval, which has no cron form", async () => {
  const user = setupUser();
  render(<Editor mode="interval" payload={{ unit: "minutes", every: 45 }} />);

  await user.click(screen.getByRole("tab", { name: "Advanced" }));

  expect(screen.getByRole("textbox", { name: "Cron Expression" })).toHaveValue(
    ""
  );
});
