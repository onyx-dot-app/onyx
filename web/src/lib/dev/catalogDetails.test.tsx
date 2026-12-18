import { render, screen } from "@tests/setup/test-utils";
import { mockFetch } from "@tests/setup/integrationTestUtils";
import CustomizeSkillPage from "@/sections/customize/CustomizeSkillPage";
import CustomizeIntegrationPage from "@/sections/customize/CustomizeIntegrationPage";
import MemberPluginDetailPage from "@/sections/plugins/MemberPluginDetailPage";
import MarketplacesPages from "@/sections/marketplaces/MarketplacesPages";
import messages from "@/i18n/messages/en.json";
import type { ContextType } from "react";
import { SeedContext } from "./hooks";

afterEach(() => jest.restoreAllMocks());

const skillId = "00000000-0000-0000-0000-000019860001";

it.each([
  {
    kind: "skill",
    page: <CustomizeSkillPage skillId={skillId} />,
    failure: messages.customize.skillPage.loadFailed,
  },
  {
    kind: "plugin",
    page: <MemberPluginDetailPage pluginId={skillId} />,
    failure: messages.plugins.member.detail.loadFailed,
  },
  {
    kind: "integration",
    page: <CustomizeIntegrationPage integrationId={9860000001} />,
    failure: messages.customize.integrationPage.loadFailed,
  },
  {
    kind: "marketplace",
    page: (
      <MarketplacesPages
        view={{ kind: "detail", id: "00000000-0000-0000-0000-000019861001" }}
        list={{
          marketplaces: [],
          error: undefined,
          isLoading: false,
          refresh: jest.fn(),
        }}
        onView={jest.fn()}
        onOpenPlugin={jest.fn()}
        onAdded={jest.fn()}
      />
    ),
    failure: messages.plugins.marketplaces.detail.loadFailed,
  },
])(
  "keeps a $kind example pending until the workspace resolves",
  async ({ page, failure }) => {
    mockFetch({
      "/api/plugins": { customs: [], builtins: [] },
      "/api/integrations": [],
    });
    const detail = (state: ContextType<typeof SeedContext>) => (
      <SeedContext.Provider value={state}>{page}</SeedContext.Provider>
    );
    const { rerender } = render(detail({ workspaceLoading: true }));
    expect(await screen.findByText(/^Loading\s*…$/)).toBeVisible();
    rerender(detail({ workspaceFailed: true }));
    expect(await screen.findByText(failure)).toBeVisible();
    rerender(detail({}));
    expect(
      await screen.findByText(messages.customize.detail.notFound)
    ).toBeVisible();
  }
);
