import { render, screen, setupUser, waitFor } from "@tests/setup/test-utils";
import {
  makeAccess,
  makeMemberIntegration,
} from "@tests/setup/memberIntegrationTestUtils";
import type { MemberIntegration } from "@/lib/integrations/types";
import CustomToolAuthCard from "@/lib/timeline/chat/message/messageComponents/CustomToolAuthCard";
import { useMemberIntegrations } from "@/lib/integrations/hooks";
import type { ToolSnapshot } from "@/lib/tools/types";
import { SWR_KEYS } from "@/lib/swr-keys";
import { mockFetch } from "@tests/setup/integrationTestUtils";

const mockTools: { current: ToolSnapshot[] } = { current: [] };

jest.mock("@/lib/tools/hooks", () => ({
  useAvailableTools: () => ({ tools: mockTools.current }),
}));

// True: the card renders the real button, not the stand-in.
const mockRealButton = { current: false };
jest.mock("@/sections/plugins/IntegrationConnectButton", () => {
  const Real = jest.requireActual<
    typeof import("@/sections/plugins/IntegrationConnectButton")
  >("@/sections/plugins/IntegrationConnectButton").default;
  return {
    __esModule: true,
    default: (props: React.ComponentProps<typeof Real>) =>
      mockRealButton.current ? (
        <Real {...props} />
      ) : (
        <button
          type="button"
          data-return-path={props.returnPath}
          onClick={props.onConnected}
        >
          Connect {props.integration?.name}
        </button>
      ),
  };
});

let integrationsFetch: jest.SpyInstance;

beforeEach(() => {
  mockRealButton.current = false;
  integrationsFetch = mockFetch({ [SWR_KEYS.integrations]: [] });
});

afterEach(() => integrationsFetch.mockRestore());

// Matches the mocked read, so revalidation does not update the card.
const loadedIntegrations = {
  swrConfig: { fallback: { [SWR_KEYS.integrations]: [] } },
};

const tool: ToolSnapshot = {
  id: 1,
  name: "example",
  display_name: "Example",
  description: "Example tool",
  definition: null,
  custom_headers: [],
  in_code_tool_id: null,
  passthrough_auth: false,
  enabled: true,
  chat_selectable: true,
  agent_creation_selectable: true,
  default_enabled: false,
  integration_id: 4,
};

test("links the sign-in to the integration that the tool list gives", () => {
  mockTools.current = [tool];
  render(
    <CustomToolAuthCard
      toolName="Example"
      toolId={1}
      integrationId={null}
      onConnected={() => {}}
    />,
    loadedIntegrations
  );
  expect(screen.getByRole("link", { name: /connect/i })).toHaveAttribute(
    "href",
    "/app/customize/integrations/4"
  );
});

test("links the sign-in to the integration that an app tool names", () => {
  mockTools.current = [];
  render(
    <CustomToolAuthCard
      toolName="GitHub"
      toolId={null}
      integrationId={9}
      onConnected={() => {}}
    />,
    loadedIntegrations
  );
  expect(screen.getByRole("link", { name: /connect/i })).toHaveAttribute(
    "href",
    "/app/customize/integrations/9"
  );
});

test("shows nothing for a tool with no integration", () => {
  mockTools.current = [{ ...tool, integration_id: null }];
  const { container } = render(
    <CustomToolAuthCard
      toolName="Example"
      toolId={1}
      integrationId={null}
      onConnected={() => {}}
    />,
    loadedIntegrations
  );
  expect(container).toBeEmptyDOMElement();
});

test("names the integration, not the tool, once the list loads", async () => {
  mockTools.current = [tool];
  const fetchMock = jest
    .spyOn(global, "fetch")
    .mockImplementation(
      async () =>
        new Response(
          JSON.stringify([makeMemberIntegration({ id: 4, name: "GitHub" })])
        )
    );
  render(
    <CustomToolAuthCard
      toolName="get_me"
      toolId={1}
      integrationId={null}
      onConnected={() => {}}
    />
  );
  expect(await screen.findByText("GitHub not connected")).toBeInTheDocument();
  expect(screen.queryByText(/get_me/)).not.toBeInTheDocument();
  fetchMock.mockRestore();
});

test("connects in place a sign-in that the user can make", async () => {
  mockTools.current = [];
  const github = makeMemberIntegration({ id: 9, name: "GitHub" });
  const fetchMock = jest
    .spyOn(global, "fetch")
    .mockImplementation(async () => new Response(JSON.stringify([github])));
  const user = setupUser();
  const onConnected = jest.fn();
  render(
    <CustomToolAuthCard
      toolName="GitHub"
      toolId={null}
      integrationId={9}
      onConnected={onConnected}
    />
  );
  const connect = await screen.findByRole("button", {
    name: "Connect GitHub",
  });
  expect(connect).toHaveAttribute("data-return-path", "/");
  expect(screen.queryByRole("link")).not.toBeInTheDocument();
  await user.click(connect);
  expect(onConnected).toHaveBeenCalledTimes(1);
  fetchMock.mockRestore();
});

test("links to the page when the sign-in works, whatever the user's on/off choice", async () => {
  mockTools.current = [];
  // Turning the integration on cannot fix a failed call of a working sign-in.
  const github = makeMemberIntegration({
    id: 9,
    name: "GitHub",
    status: {
      state: "connected",
      reason: null,
      uses_organization_connection: false,
    },
    access: makeAccess({
      reason: "turned_off",
      user_choice: false,
      user_enabled: false,
    }),
  });
  const fetchMock = jest
    .spyOn(global, "fetch")
    .mockImplementation(async () => new Response(JSON.stringify([github])));
  render(
    <CustomToolAuthCard
      toolName="GitHub"
      toolId={null}
      integrationId={9}
      onConnected={() => {}}
    />
  );
  expect(await screen.findByRole("link", { name: /connect/i })).toHaveAttribute(
    "href",
    "/app/customize/integrations/9"
  );
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
  fetchMock.mockRestore();
});

test("links to the page for a sign-in that only an admin can fix", async () => {
  mockTools.current = [];
  const shared = makeMemberIntegration({
    id: 9,
    name: "GitHub",
    auth_mode: "shared",
    access: makeAccess({
      state: "not_available",
      reason: "organization_not_connected",
    }),
  });
  const fetchMock = jest
    .spyOn(global, "fetch")
    .mockImplementation(async () => new Response(JSON.stringify([shared])));
  render(
    <CustomToolAuthCard
      toolName="GitHub"
      toolId={null}
      integrationId={9}
      onConnected={() => {}}
    />
  );
  expect(await screen.findByText("GitHub not connected")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: /connect/i })).toHaveAttribute(
    "href",
    "/app/customize/integrations/9"
  );
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
  fetchMock.mockRestore();
});

test("Connect in place looks like the link to the page", async () => {
  mockTools.current = [];
  mockRealButton.current = true;
  const look = (control: HTMLElement) => ({
    height: [...control.classList].find((name) => name.startsWith("h-")),
    prominence: control.getAttribute("data-interactive-prominence"),
  });
  const card = (integration: MemberIntegration) => {
    const fetchMock = jest
      .spyOn(global, "fetch")
      .mockImplementation(
        async () => new Response(JSON.stringify([integration]))
      );
    const view = render(
      <CustomToolAuthCard
        toolName="GitHub"
        toolId={null}
        integrationId={9}
        onConnected={() => {}}
      />
    );
    return () => {
      view.unmount();
      fetchMock.mockRestore();
    };
  };

  const github = { id: 9, name: "GitHub" };
  const closeLink = card(
    makeMemberIntegration({
      ...github,
      auth_mode: "shared",
      access: makeAccess({
        state: "not_available",
        reason: "organization_not_connected",
      }),
    })
  );
  await screen.findByText("GitHub not connected");
  const link = look(screen.getByRole("link", { name: /connect/i }));
  closeLink();

  const closeButton = card(makeMemberIntegration(github));
  const button = look(
    await screen.findByRole("button", { name: "Connect GitHub" })
  );
  closeButton();

  expect(link.height).toBeDefined();
  expect(button).toEqual(link);
});

test("an Onyx login without a working Onyx sign-in says to sign in with SSO, as an error, with no Connect", async () => {
  mockRealButton.current = true;
  const serverReason =
    "Sign in to Onyx with single sign-on to use this integration.";
  const fetchMock = jest.spyOn(global, "fetch").mockImplementation(
    async () =>
      new Response(
        JSON.stringify([
          makeMemberIntegration({
            id: 9,
            name: "Wiki",
            auth_method: "onyx_login",
            status: {
              state: "not_connected",
              reason: serverReason,
              uses_organization_connection: false,
            },
            access: makeAccess({
              reason: "onyx_login_unavailable",
              message: serverReason,
            }),
          }),
        ])
      )
  );
  render(
    <CustomToolAuthCard
      toolName="Wiki"
      toolId={null}
      integrationId={9}
      onConnected={() => {}}
    />
  );

  expect(
    await screen.findByText(
      "This integration uses your single sign-on. Sign out of Onyx and sign in again with SSO to use it."
    )
  ).toHaveClass("text-status-error-05");
  expect(screen.queryByText(serverReason)).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Connect Wiki" })
  ).not.toBeInTheDocument();
  fetchMock.mockRestore();
});

function Statuses() {
  useMemberIntegrations();
  return null;
}

test("reads the integration statuses again", async () => {
  mockTools.current = [tool];
  const fetchMock = jest
    .spyOn(global, "fetch")
    .mockImplementation(async () => new Response(JSON.stringify([])));
  const reads = () =>
    fetchMock.mock.calls.filter(
      ([input]) => String(input) === "/api/integrations"
    ).length;
  const { rerender } = render(<Statuses />);
  await waitFor(() => expect(reads()).toBe(1));
  rerender(
    <>
      <Statuses />
      <CustomToolAuthCard
        toolName="Example"
        toolId={1}
        integrationId={null}
        onConnected={() => {}}
      />
    </>
  );
  await waitFor(() => expect(reads()).toBe(2));
  fetchMock.mockRestore();
});
