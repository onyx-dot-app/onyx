import { render, screen, setupUser, within } from "@tests/setup/test-utils";
import { useSystemUsage } from "@/lib/usage/hooks";
import type { SystemUsageResponse } from "@/lib/usage/systemUsage";
import SystemUsagePanel from "@/views/admin/SystemUsagePanel";

jest.mock("@/lib/usage/hooks", () => ({
  useSystemUsage: jest.fn(),
}));

jest.mock("@/lib/settings/hooks", () => ({
  useSettings: () => ({ appName: "Onyx" }),
}));

const mockUseSystemUsage = useSystemUsage as jest.MockedFunction<
  typeof useSystemUsage
>;

beforeAll(() => {
  Element.prototype.scrollIntoView = jest.fn();
  Element.prototype.hasPointerCapture = jest.fn();
  Element.prototype.setPointerCapture = jest.fn();
  Element.prototype.releasePointerCapture = jest.fn();
});

const SYSTEM_USAGE_RESPONSE = {
  start: "2026-09-01",
  end: "2026-09-02",
  categories: [
    {
      category: "image_summarization",
      totals: {
        input_tokens: 100,
        output_tokens: 20,
        cache_read_tokens: 0,
        cache_creation_tokens: 0,
        cost_cents: 200,
      },
      records: [
        {
          attribution: "ATTRIBUTED",
          model: "claude-sonnet",
          flow: "image_summarization",
          provider: "anthropic",
          day: "2026-09-01",
          input_tokens: 100,
          output_tokens: 20,
          cache_read_tokens: 0,
          cache_creation_tokens: 0,
          cost_cents: 200,
        },
      ],
    },
    {
      category: "unattributed",
      totals: {
        input_tokens: 50,
        output_tokens: 10,
        cache_read_tokens: 0,
        cache_creation_tokens: 0,
        cost_cents: 100,
      },
      records: [
        {
          attribution: "UNATTRIBUTED",
          model: "gpt-6-sol",
          flow: "untagged_invoke",
          provider: "openai",
          day: "2026-09-01",
          input_tokens: 50,
          output_tokens: 10,
          cache_read_tokens: 0,
          cache_creation_tokens: 0,
          cost_cents: 100,
        },
      ],
    },
  ],
} satisfies SystemUsageResponse;

function mockLoadedUsage(): void {
  mockUseSystemUsage.mockReturnValue({
    usage: SYSTEM_USAGE_RESPONSE,
    isLoading: false,
    error: undefined,
    refetch: jest.fn(),
  });
}

test("shows system and unattributed spend by category", () => {
  mockLoadedUsage();

  render(<SystemUsagePanel />);

  expect(screen.getByText("System Usage")).toBeInTheDocument();
  expect(screen.getByText(/System usage is LLM activity/)).toBeInTheDocument();
  // The top category is in the table, and also in the summary card.
  const inTable = within(screen.getByRole("table")).getAllByText(
    "Image summarization"
  );
  expect(inTable.length).toBeGreaterThan(0);
  expect(screen.getAllByText("Image summarization").length).toBeGreaterThan(
    inTable.length
  );
  expect(screen.getAllByText("Unattributed").length).toBeGreaterThan(0);
  expect(
    screen.getByRole("columnheader", { name: "Spend" })
  ).toBeInTheDocument();
  expect(screen.queryByText(/@/)).not.toBeInTheDocument();
});
