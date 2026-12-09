import { render, screen } from "@tests/setup/test-utils";
import userEvent from "@testing-library/user-event";
import TrialCountdown from "@/sections/playground-trial/TrialCountdown";
import type { PlaygroundTrial } from "@/lib/playground-trial/types";

const END = new Date(2026, 11, 21, 9, 0);

function trial(
  phase: PlaygroundTrial["phase"],
  daysLeft: number
): PlaygroundTrial {
  return { trialEnd: END, phase, daysLeft };
}

describe("trial countdown", () => {
  test.each([
    [trial("early", 12), "12 days left"],
    [trial("last", 1), "1 day left"],
    [trial("today", 0), "Last day"],
    [trial("ended", -1), "Trial ended"],
  ])("shows the phase's label", (shown, label) => {
    render(<TrialCountdown trial={shown} />);
    expect(screen.getByText(label)).toBeInTheDocument();
  });

  test("gives the end date on hover", async () => {
    render(<TrialCountdown trial={trial("early", 12)} />);
    await userEvent.hover(screen.getByText("12 days left"));
    expect(await screen.findByRole("tooltip")).toHaveTextContent(
      "Trial ends Dec 21"
    );
  });

  test("says the trial ends today on the last day", async () => {
    render(<TrialCountdown trial={trial("today", 0)} />);
    await userEvent.hover(screen.getByText("Last day"));
    expect(await screen.findByRole("tooltip")).toHaveTextContent(
      "Trial ends today"
    );
  });
});
