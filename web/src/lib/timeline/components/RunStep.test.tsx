import { render, screen } from "@tests/setup/test-utils";
import { RunStep } from "@/lib/timeline/components/RunStep";
import type { TimelineEntryStatus } from "@/lib/timeline/types";

test.each([
  ["streaming", "Executing Create issue..."],
  ["done", "Executed Create issue"],
  ["error", "Executed Create issue"],
  ["waiting", "Create issue"],
  ["stopped", "Create issue"],
] as const satisfies [TimelineEntryStatus, string][])(
  "a %s step shows the title for its status: %s",
  (status, shown) => {
    render(
      <RunStep
        status={status}
        title="Executing Create issue..."
        doneTitle="Executed Create issue"
        neutralTitle="Create issue"
        note="Waiting for your approval"
      />
    );
    expect(screen.getByText(shown)).toBeInTheDocument();
    expect(screen.getByText("Waiting for your approval")).toBeInTheDocument();
  }
);

test("a step without a neutral title keeps its running title while it waits", () => {
  render(<RunStep status="waiting" title="Executing Create issue..." />);
  expect(screen.getByText("Executing Create issue...")).toBeInTheDocument();
});
