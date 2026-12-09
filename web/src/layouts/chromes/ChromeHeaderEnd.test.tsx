import { render, screen } from "@tests/setup/test-utils";
import ChromeHeaderEnd from "@/layouts/chromes/ChromeHeaderEnd";

let mockSettings: {
  is_playground?: boolean;
  playground_trial_end?: string | null;
} = {};

jest.mock("@/lib/settings/hooks", () => ({
  useSettings: () => mockSettings,
}));

const inDays = (days: number) =>
  new Date(Date.now() + (days * 24 + 1) * 60 * 60 * 1000).toISOString();

describe("chrome header end", () => {
  test("shows the trial's days left on the playground", () => {
    mockSettings = { is_playground: true, playground_trial_end: inDays(12) };
    render(<ChromeHeaderEnd />);
    expect(screen.getByText(/days left/)).toBeInTheDocument();
  });

  test("is empty off the playground", () => {
    mockSettings = { is_playground: false, playground_trial_end: inDays(12) };
    const { container } = render(<ChromeHeaderEnd />);
    expect(container).toBeEmptyDOMElement();
  });

  test("is empty while the end date is unknown", () => {
    mockSettings = { is_playground: true, playground_trial_end: null };
    const { container } = render(<ChromeHeaderEnd />);
    expect(container).toBeEmptyDOMElement();
  });
});
