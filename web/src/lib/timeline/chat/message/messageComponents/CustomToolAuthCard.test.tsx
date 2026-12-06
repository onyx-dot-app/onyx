import { render, screen, setupUser, waitFor } from "@tests/setup/test-utils";
import { makeMemberIntegration } from "@tests/setup/memberIntegrationTestUtils";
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

jest.mock("@/sections/plugins/IntegrationConnectButton", () => ({
  __esModule: true,
  default: ({
    integration,
    returnPath,
    onConnected,
  }: {
    integration: MemberIntegration;
    returnPath: string;
    onConnected: () => void;
  }) => (
    <button type="button" data-return-path={returnPath} onClick={onConnected}>
      Connect {integration.name}
    </button>
  ),
}));

let integrationsFetch: jest.SpyInstance;

beforeEach(() => {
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
    <CustomToolAuthCard toolName="Example" toolId={1} integrationId={null} />,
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
    <CustomToolAuthCard toolName="GitHub" toolId={null} integrationId={9} />,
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
    <CustomToolAuthCard toolName="Example" toolId={1} integrationId={null} />,
    loadedIntegrations
  );
  expect(container).toBeEmptyDOMElement();
});

test("names the integration, not the tool, once the list loads", async () => {
  mockTools.current = [tool];
  const fetchMock = jest
    .spyOn(global, "fetch")
    .mockImplementation(
      async () => new Response(JSON.stringify([{ id: 4, name: "GitHub" }]))
    );
  render(
    <CustomToolAuthCard toolName="get_me" toolId={1} integrationId={null} />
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
  render(
    <CustomToolAuthCard toolName="GitHub" toolId={null} integrationId={9} />
  );
  const connect = await screen.findByRole("button", {
    name: "Connect GitHub",
  });
  expect(connect).toHaveAttribute("data-return-path", "/");
  expect(screen.queryByRole("link")).not.toBeInTheDocument();
  await user.click(connect);
  expect(screen.queryByText("GitHub not connected")).not.toBeInTheDocument();
  fetchMock.mockRestore();
});

test("links to the page for a sign-in that only an admin can fix", async () => {
  mockTools.current = [];
  const shared = makeMemberIntegration({
    id: 9,
    name: "GitHub",
    auth_mode: "shared",
  });
  const fetchMock = jest
    .spyOn(global, "fetch")
    .mockImplementation(async () => new Response(JSON.stringify([shared])));
  render(
    <CustomToolAuthCard toolName="GitHub" toolId={null} integrationId={9} />
  );
  expect(await screen.findByText("GitHub not connected")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: /connect/i })).toHaveAttribute(
    "href",
    "/app/customize/integrations/9"
  );
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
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
      <CustomToolAuthCard toolName="Example" toolId={1} integrationId={null} />
    </>
  );
  await waitFor(() => expect(reads()).toBe(2));
  fetchMock.mockRestore();
});
