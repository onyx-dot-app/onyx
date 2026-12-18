import { render, screen } from "@tests/setup/test-utils";
import { mockFetch } from "@tests/setup/integrationTestUtils";
import {
  makeAccess,
  makeMemberIntegration,
} from "@tests/setup/memberIntegrationTestUtils";
import CustomizeAgentPage from "@/sections/customize/CustomizeAgentPage";
import messages from "@/i18n/messages/en.json";

const copy = messages.agents.page;

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  usePathname: () => "/app/customize/agents/7",
  useSearchParams: () => new URLSearchParams(),
}));

const agent = {
  id: 7,
  name: "Support agent",
  description: "Answers support questions",
  is_public: true,
  installation_policy: "AVAILABLE",
  builtin_persona: false,
  owner: { id: "user-1", email: "owner@example.com" },
  owner_group: null,
  document_sets: [],
  user_file_ids: [],
  hierarchy_nodes: [],
  attached_documents: [],
  starter_messages: [],
  system_prompt: null,
  integrations: [
    { integration_id: 1, integration_name: "Linear", action_settings: {} },
    { integration_id: 2, integration_name: "Jira", action_settings: {} },
  ],
};

afterEach(() => jest.restoreAllMocks());

test("names the agent's integrations the viewer cannot use", async () => {
  mockFetch({
    "/api/persona/7": agent,
    "/api/integrations": [
      makeMemberIntegration({ id: 1, name: "Linear" }),
      makeMemberIntegration({
        id: 2,
        name: "Jira",
        access: makeAccess({ reason: "no_access" }),
      }),
    ],
  });
  render(<CustomizeAgentPage agentId={7} />);

  expect(await screen.findByText(copy.unusable.label)).toBeVisible();
  expect(
    screen.getByText(copy.unusable.value.replace("{names}", "Jira"))
  ).toBeVisible();
});

test("shows no warning when the viewer can use every integration", async () => {
  mockFetch({
    "/api/persona/7": agent,
    "/api/integrations": [
      makeMemberIntegration({ id: 1, name: "Linear" }),
      makeMemberIntegration({ id: 2, name: "Jira" }),
    ],
  });
  render(<CustomizeAgentPage agentId={7} />);

  expect(await screen.findByText("Linear, Jira")).toBeVisible();
  expect(screen.queryByText(copy.unusable.label)).not.toBeInTheDocument();
});
