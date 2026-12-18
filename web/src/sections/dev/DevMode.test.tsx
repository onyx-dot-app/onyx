import { render, screen, setupUser, within } from "@tests/setup/test-utils";
import { mockFetch } from "@tests/setup/integrationTestUtils";
import { SWR_KEYS } from "@/lib/swr-keys";
import { Permission } from "@/lib/types";
import { hasAnyAdminPermission } from "@/lib/permissions/utils";
import { DevMode, previewPermissions } from "./DevMode";

it("keeps curator capabilities scoped and basic users out of admin navigation", () => {
  const basic = previewPermissions("basic");
  const curator = previewPermissions("curator");
  const admin = previewPermissions("admin");
  expect(hasAnyAdminPermission(basic.adminCapabilities)).toBe(false);
  expect(curator.permissions).toEqual(basic.permissions);
  expect(curator.adminCapabilities).toContain(Permission.MANAGE_CONNECTORS);
  expect(curator.adminCapabilities).not.toContain(
    Permission.FULL_ADMIN_PANEL_ACCESS
  );
  expect(admin.permissions).toContain(Permission.FULL_ADMIN_PANEL_ACCESS);
});

jest.mock("@/providers/UserProvider", () => ({
  UserContext: jest.requireActual("react").createContext(null),
  useUser: () => ({ user: { id: "member" }, permissions: [] }),
}));
jest.mock("@/hooks/useChatSessions", () => () => ({
  refreshChatSessions: jest.fn(),
}));
jest.mock("next/navigation", () => ({
  ...jest.requireActual("@tests/setup/mocks/nextNavigation").nextNavigationMock,
  usePathname: () => window.location.pathname,
  useSearchParams: () => new URLSearchParams(window.location.search),
}));

it.each([
  ["/app", true],
  ["/app?chatId=gallery-chat", true],
  ["/app?chatId=4f4e5958-feca-8aaa-7bbb-000000000001", true],
  ["/app?chatId=4f4e5958-feca-8aaa-bbbb-000000000001", false],
  ["/app?chatId=dev-chat-1", false],
  ["/app?agentId=9860000001", false],
  ["/app?sharedChatId=shared", false],
] as const)(
  "shows when sending may incur charges at %s",
  async (path, live) => {
    const previous = window.location.href;
    window.history.replaceState(null, "", path);
    const fetch = mockFetch({
      [SWR_KEYS.devWorkspace]: {
        profiles: { chats: "populated" },
        ids: {},
        revision: null,
        gallery: { ids: ["gallery-chat"], kept: 0, total: 1 },
        records: [],
        runs: [],
        mock_chats: [],
        run_chats: {},
      },
    });
    try {
      const user = setupUser();
      render(<DevMode>{null}</DevMode>);
      await user.click(screen.getByRole("button", { name: "Dev mode" }));
      const panel = await screen.findByRole("dialog");
      const warning = within(panel).queryByText(/uses the configured model/);
      if (live) {
        expect(warning).toBeVisible();
        expect(within(panel).getByText("Live LLM")).toBeVisible();
      } else expect(warning).not.toBeInTheDocument();
      if (path.includes("4f4e5958") && !live)
        expect(within(panel).getByText("Mock LLM")).toBeVisible();
    } finally {
      fetch.mockRestore();
      window.history.replaceState(null, "", previous);
    }
  }
);

it("retries a failed workspace load without switching seeders", async () => {
  const previous = window.location.href;
  window.history.replaceState(null, "", "/app");
  const workspace = jest
    .fn()
    .mockReturnValueOnce(new Response(null, { status: 500 }))
    .mockReturnValue({
      profiles: {},
      ids: {},
      gallery: { ids: [], total: 1, kept: 0 },
      records: [],
      runs: [],
      mock_chats: [],
      run_chats: {},
    });
  const fetch = mockFetch({ [SWR_KEYS.devWorkspace]: workspace });
  try {
    const user = setupUser();
    render(<DevMode>{null}</DevMode>);
    await user.click(screen.getByRole("button", { name: "Dev mode" }));
    const retry = await screen.findByRole("button", { name: /Retry/ });
    expect(
      screen.queryByRole("button", { name: "Local workspace" })
    ).not.toBeInTheDocument();
    expect(screen.queryByText("Seed all")).not.toBeInTheDocument();
    await user.click(retry);
    expect(
      await screen.findByRole("button", { name: "Local workspace" })
    ).toBeVisible();
    expect(workspace).toHaveBeenCalledTimes(2);
  } finally {
    fetch.mockRestore();
    window.history.replaceState(null, "", previous);
  }
});
