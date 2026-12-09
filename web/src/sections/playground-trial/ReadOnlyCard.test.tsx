import { render, screen } from "@tests/setup/test-utils";
import userEvent from "@testing-library/user-event";
import ReadOnlyCard from "@/sections/playground-trial/ReadOnlyCard";
import type { SalesHandoff } from "@/lib/playground-sales/types";
import {
  ASK_ADMIN_HANDOFF,
  NO_HANDOFF,
  panelHandoff,
} from "@tests/setup/salesHandoffTestUtils";

const NOW = new Date("2026-12-15T12:00:00Z");
let mockSettings: Record<string, unknown> = {};
let mockHandoff: SalesHandoff = NO_HANDOFF;

jest.mock("@/lib/settings/hooks", () => ({
  useSettings: () => mockSettings,
}));
jest.mock("@/lib/playground-sales/hooks", () => ({
  useSalesHandoff: () => mockHandoff,
}));
jest.mock("@opal/hooks", () => ({
  ...jest.requireActual<typeof import("@opal/hooks")>("@opal/hooks"),
  useNowMinute: () => NOW.getTime(),
}));

function readOnlyUntil(deleteAt: string, trialEnd: string) {
  mockSettings = {
    is_playground: true,
    application_status: "read_only",
    playground_trial_end: trialEnd,
    playground_delete_at: deleteAt,
  };
}

beforeEach(() => {
  mockHandoff = NO_HANDOFF;
  readOnlyUntil("2026-12-21T12:00:00Z", "2026-12-14T12:00:00Z");
});

describe("the read-only card", () => {
  test("counts the days to the delete and gives an admin the panel", async () => {
    const open = jest.fn();
    mockHandoff = panelHandoff(open);
    render(<ReadOnlyCard />);

    expect(screen.getByText("Read-only")).toBeInTheDocument();
    expect(
      screen.getByText("6 days until your workspace is deleted")
    ).toBeInTheDocument();
    await userEvent.click(
      screen.getByRole("button", { name: "Talk to sales" })
    );
    expect(open).toHaveBeenCalled();
  });

  test("on the last day it gives the date and sends a member to their admin", () => {
    mockHandoff = ASK_ADMIN_HANDOFF;
    readOnlyUntil("2026-12-16T09:00:00Z", "2026-12-09T09:00:00Z");
    render(<ReadOnlyCard />);

    expect(screen.getByText("Deleted tomorrow")).toBeInTheDocument();
    expect(
      screen.getByText(/Your workspace is deleted on Dec 16, 2026/)
    ).toBeInTheDocument();
    expect(screen.getByText("Contact your admin.")).toBeInTheDocument();
    expect(screen.queryByRole("button")).toBeNull();
  });

  test("shows nothing while the workspace is open", () => {
    mockSettings = { ...mockSettings, application_status: "active" };
    const { container } = render(<ReadOnlyCard />);

    expect(container).toBeEmptyDOMElement();
  });
});
