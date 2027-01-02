import { render, screen } from "@tests/setup/test-utils";
import userEvent from "@testing-library/user-event";
import ReadOnlyExplainer from "@/sections/playground-trial/ReadOnlyExplainer";
import type { SalesHandoff } from "@/lib/playground-sales/types";
import {
  ASK_ADMIN_HANDOFF,
  panelHandoff,
} from "@tests/setup/salesHandoffTestUtils";

let mockSettings: Record<string, unknown> = {};
let mockHandoff: SalesHandoff = ASK_ADMIN_HANDOFF;

jest.mock("@/lib/settings/hooks", () => ({
  useSettings: () => mockSettings,
}));
jest.mock("@/lib/playground-sales/hooks", () => ({
  useSalesHandoff: () => mockHandoff,
}));
jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({ user: { id: "user-1" } }),
}));

beforeEach(() => {
  localStorage.clear();
  mockHandoff = ASK_ADMIN_HANDOFF;
  mockSettings = { is_playground: true, application_status: "read_only" };
});

describe("the read-only explainer", () => {
  test("shows until dismissed, then not again", async () => {
    const { unmount } = render(<ReadOnlyExplainer />);

    expect(await screen.findByRole("dialog")).toHaveTextContent(
      "It can still be extended. Contact your admin."
    );
    await userEvent.click(
      screen.getByRole("button", { name: "Continue read-only" })
    );
    expect(screen.queryByRole("dialog")).toBeNull();
    unmount();

    render(<ReadOnlyExplainer />);
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  test("an admin can go straight to sales", async () => {
    const open = jest.fn();
    mockHandoff = panelHandoff(open);
    render(<ReadOnlyExplainer />);

    await userEvent.click(
      await screen.findByRole("button", { name: "Talk to sales" })
    );

    expect(open).toHaveBeenCalled();
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  test("stays closed while the workspace is open", () => {
    mockSettings = { is_playground: true, application_status: "active" };
    render(<ReadOnlyExplainer />);

    expect(screen.queryByRole("dialog")).toBeNull();
  });

  test("closes when the workspace opens again, as after an extension", async () => {
    const { rerender } = render(<ReadOnlyExplainer />);
    expect(await screen.findByRole("dialog")).toBeInTheDocument();

    mockSettings = { is_playground: true, application_status: "active" };
    rerender(<ReadOnlyExplainer />);

    expect(screen.queryByRole("dialog")).toBeNull();
  });

  test("still closes when the browser cannot store the dismissal", async () => {
    const setItem = jest
      .spyOn(Storage.prototype, "setItem")
      .mockImplementation(() => {
        throw new Error("QuotaExceededError");
      });
    render(<ReadOnlyExplainer />);

    await userEvent.click(
      await screen.findByRole("button", { name: "Continue read-only" })
    );

    expect(screen.queryByRole("dialog")).toBeNull();
    setItem.mockRestore();
  });

  test("shows when the browser cannot read the dismissal", async () => {
    const getItem = jest
      .spyOn(Storage.prototype, "getItem")
      .mockImplementation(() => {
        throw new Error("SecurityError");
      });
    render(<ReadOnlyExplainer />);

    expect(await screen.findByRole("dialog")).toBeInTheDocument();
    getItem.mockRestore();
  });
});
