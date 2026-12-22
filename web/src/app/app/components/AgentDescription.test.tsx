import { render, screen } from "@tests/setup/test-utils";
import { makeMemberIntegration } from "@tests/setup/memberIntegrationTestUtils";
import AgentDescription from "@/app/app/components/AgentDescription";
import type { MinimalAgent } from "@/lib/agents/types";
import { SWR_KEYS } from "@/lib/swr-keys";

const agent = {
  id: 28,
  name: "DeepWiki Researcher",
  description: "Reads repository wikis.",
} as unknown as MinimalAgent;

const deepWiki = makeMemberIntegration({
  id: 7,
  name: "DeepWiki",
  server_url: "https://mcp.deepwiki.com/mcp",
});
const linear = makeMemberIntegration({ id: 8, name: "Linear" });
const notOnAgent = makeMemberIntegration({ id: 9, name: "Weather API" });

function renderFor(agentIntegrationIds: number[]) {
  return render(<AgentDescription agent={agent} />, {
    swrConfig: {
      revalidateOnMount: false,
      fallback: {
        [SWR_KEYS.integrations]: [deepWiki, linear, notOnAgent],
        [SWR_KEYS.agentIntegrationIds(agent.id)]: agentIntegrationIds,
      },
    },
  });
}

describe("AgentDescription", () => {
  it("lists the agent's integrations with their logos", async () => {
    renderFor([deepWiki.id, linear.id]);

    expect(screen.getByText("Reads repository wikis.")).toBeInTheDocument();
    for (const name of ["DeepWiki", "Linear"]) {
      const tag = (await screen.findByText(name)).closest(".opal-tag");
      expect(tag?.querySelector("svg")).not.toBeNull();
    }
    expect(screen.queryByText("Weather API")).not.toBeInTheDocument();
  });

  it("shows only the description for an agent with no integrations", () => {
    const { container } = renderFor([]);

    expect(screen.getByText("Reads repository wikis.")).toBeInTheDocument();
    expect(container.querySelector("svg")).toBeNull();
  });
});
