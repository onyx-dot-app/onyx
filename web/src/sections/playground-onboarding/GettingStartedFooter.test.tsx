import { render, screen } from "@tests/setup/test-utils";
import GettingStartedFooter from "@/sections/playground-onboarding/GettingStartedFooter";

let mockReadOnly = false;

jest.mock("@/lib/playground-onboarding/hooks", () => ({
  useGettingStarted: () => ({ done: 1, total: 6 }),
}));
jest.mock("@/lib/playground-trial/hooks", () => ({
  usePlaygroundReadOnly: () => mockReadOnly,
}));
jest.mock("@/sections/playground-onboarding/GettingStartedCard", () => ({
  __esModule: true,
  default: () => <p>Getting started card</p>,
}));

beforeEach(() => {
  mockReadOnly = false;
});

test("the creator sees the getting-started card", () => {
  render(<GettingStartedFooter />);
  expect(screen.getByText("Getting started card")).toBeVisible();
});

test("the read-only week shows no getting-started card", () => {
  mockReadOnly = true;
  render(<GettingStartedFooter />);
  expect(screen.queryByText("Getting started card")).not.toBeInTheDocument();
});
