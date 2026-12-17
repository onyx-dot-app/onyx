import { render } from "@tests/setup/test-utils";
import PlaygroundTrialCountdown from "@/sections/playground-trial/PlaygroundTrialCountdown";

let mockSettings: {
  is_playground?: boolean;
  playground_trial_end?: string | null;
} = {};

jest.mock("@/lib/settings/hooks", () => ({
  useSettings: () => mockSettings,
}));

describe("playground trial countdown", () => {
  test("shows nothing while the end date is unknown", () => {
    mockSettings = { is_playground: true, playground_trial_end: null };
    const { container } = render(<PlaygroundTrialCountdown />);
    expect(container).toBeEmptyDOMElement();
  });

  test("shows nothing off the playground", () => {
    mockSettings = {
      is_playground: false,
      playground_trial_end: "2099-01-01T00:00:00Z",
    };
    const { container } = render(<PlaygroundTrialCountdown />);
    expect(container).toBeEmptyDOMElement();
  });
});
