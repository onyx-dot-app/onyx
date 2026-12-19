import { describe, expect, it } from "@jest/globals";

import {
  agentMatchesSearch,
  buildAgentRail,
  DEFAULT_AGENT_ID,
  MinimalAgent,
  resolveLiveAgent,
  resolvePinnedAgents,
  splitAgentsForGallery,
  withUserPolicies,
} from "@/chat/agents";

function agent(
  overrides: Partial<MinimalAgent> & { id: number },
): MinimalAgent {
  return {
    name: `Agent ${overrides.id}`,
    description: "",
    starter_messages: null,
    uploaded_image_id: null,
    icon_name: null,
    is_public: true,
    is_listed: true,
    installation_policy: "AVAILABLE",
    builtin_persona: false,
    display_priority: null,
    labels: [],
    tools: [],
    knowledge_sources: [],
    ...overrides,
  };
}

const defaultAgent = agent({ id: DEFAULT_AGENT_ID, builtin_persona: true });

describe("resolvePinnedAgents", () => {
  it("returns [] when there are no agents", () => {
    expect(resolvePinnedAgents([], [1, 2])).toEqual([]);
  });

  it("resolves explicit pinned ids in order, dropping unknown ids", () => {
    const agents = [agent({ id: 1 }), agent({ id: 2 }), agent({ id: 3 })];
    expect(resolvePinnedAgents(agents, [3, 99, 1]).map((a) => a.id)).toEqual([
      3, 1,
    ]);
  });

  it("falls back to required and default agents (excluding id 0) when pinned is null/undefined", () => {
    const agents = [
      // An on-by-default id 0 agent must still be excluded from the fallback.
      agent({
        id: DEFAULT_AGENT_ID,
        builtin_persona: true,
        installation_policy: "DEFAULT",
      }),
      agent({ id: 1, installation_policy: "DEFAULT" }),
      agent({ id: 2, installation_policy: "AVAILABLE" }),
      agent({ id: 3, installation_policy: "REQUIRED" }),
    ];
    expect(resolvePinnedAgents(agents, null).map((a) => a.id)).toEqual([1, 3]);
    expect(resolvePinnedAgents(agents, undefined).map((a) => a.id)).toEqual([
      1, 3,
    ]);
  });

  it("treats an explicit empty array as empty (no fallback)", () => {
    const agents = [agent({ id: 1, installation_policy: "DEFAULT" })];
    expect(resolvePinnedAgents(agents, [])).toEqual([]);
  });
});

describe("resolveLiveAgent", () => {
  const agents = [
    defaultAgent,
    agent({ id: 1, installation_policy: "DEFAULT" }),
    agent({ id: 2 }),
  ];

  it("returns null when no agents are loaded", () => {
    expect(
      resolveLiveAgent({
        agents: [],
        pinnedAgents: [],
        disableDefaultAssistant: false,
        selectedAgentId: 1,
        sessionPersonaId: null,
      }),
    ).toBeNull();
  });

  it("an existing session's persona wins over everything", () => {
    expect(
      resolveLiveAgent({
        agents,
        pinnedAgents: [],
        disableDefaultAssistant: false,
        selectedAgentId: 2,
        sessionPersonaId: 1,
      })?.id,
    ).toBe(1);
  });

  it("uses an explicit selection when there is no session", () => {
    expect(
      resolveLiveAgent({
        agents,
        pinnedAgents: [],
        disableDefaultAssistant: false,
        selectedAgentId: 2,
        sessionPersonaId: null,
      })?.id,
    ).toBe(2);
  });

  it("defaults to the id-0 agent when enabled", () => {
    expect(
      resolveLiveAgent({
        agents,
        pinnedAgents: [agent({ id: 1 })],
        disableDefaultAssistant: false,
        selectedAgentId: null,
        sessionPersonaId: null,
      })?.id,
    ).toBe(DEFAULT_AGENT_ID);
  });

  it("skips id 0 and prefers a non-default pinned agent when the default is disabled", () => {
    expect(
      resolveLiveAgent({
        agents,
        pinnedAgents: [defaultAgent, agent({ id: 2 })],
        disableDefaultAssistant: true,
        selectedAgentId: null,
        sessionPersonaId: null,
      })?.id,
    ).toBe(2);
  });

  it("ignores an explicit default-agent (id 0) selection when the default is disabled", () => {
    expect(
      resolveLiveAgent({
        agents,
        pinnedAgents: [agent({ id: 2 })],
        disableDefaultAssistant: true,
        selectedAgentId: DEFAULT_AGENT_ID,
        sessionPersonaId: null,
      })?.id,
    ).toBe(2);
  });
});

describe("resolveLiveAgent with no pins", () => {
  const agents = [
    agent({ id: 2 }),
    agent({ id: 1, installation_policy: "DEFAULT" }),
  ];

  it("prefers a recommended agent when the default is disabled", () => {
    expect(
      resolveLiveAgent({
        agents,
        pinnedAgents: [],
        disableDefaultAssistant: true,
        selectedAgentId: null,
        sessionPersonaId: null,
      })?.id,
    ).toBe(1);
  });

  it("prefers a recommended agent when there is no id-0 agent", () => {
    expect(
      resolveLiveAgent({
        agents,
        pinnedAgents: [],
        disableDefaultAssistant: false,
        selectedAgentId: null,
        sessionPersonaId: null,
      })?.id,
    ).toBe(1);
  });
});

describe("resolveLiveAgent with the user's states", () => {
  it("skips an On by default agent the user turned off", () => {
    const agents = withUserPolicies(
      [agent({ id: 1, installation_policy: "DEFAULT" }), agent({ id: 2 })],
      [
        {
          persona_id: 1,
          installation_policy: "DEFAULT",
          active: false,
          can_toggle: true,
        },
        {
          persona_id: 2,
          installation_policy: "AVAILABLE",
          active: true,
          can_toggle: true,
        },
      ],
    );
    expect(
      resolveLiveAgent({
        agents,
        pinnedAgents: [],
        disableDefaultAssistant: true,
        selectedAgentId: null,
        sessionPersonaId: null,
      })?.id,
    ).toBe(2);
  });
});

describe("withUserPolicies", () => {
  const state = (
    persona_id: number,
    installation_policy: "REQUIRED" | "DEFAULT" | "AVAILABLE",
  ) => ({ persona_id, installation_policy, active: true, can_toggle: true });

  it("recommends an agent that the user's group requires", () => {
    const agents = withUserPolicies(
      [agent({ id: 1 }), agent({ id: 2, installation_policy: "DEFAULT" })],
      [state(1, "REQUIRED"), state(2, "AVAILABLE")],
    );
    const { recommended, all } = splitAgentsForGallery(agents, "");
    expect(recommended.map((a) => a.id)).toEqual([1]);
    expect(all.map((a) => a.id)).toEqual([2]);
  });

  it("does not recommend an agent the user cannot turn on", () => {
    const [only] = withUserPolicies(
      [agent({ id: 3, installation_policy: "REQUIRED" })],
      [],
    );
    expect(only?.installation_policy).toBe("AVAILABLE");
  });
});

describe("buildAgentRail", () => {
  const all = [
    defaultAgent,
    agent({ id: 1 }),
    agent({ id: 2 }),
    agent({ id: 5 }),
  ];

  it("excludes the default agent", () => {
    expect(
      buildAgentRail([defaultAgent, agent({ id: 1 })], all, null).map(
        (a) => a.id,
      ),
    ).toEqual([1]);
  });

  it("appends the current agent when it isn't already pinned", () => {
    expect(buildAgentRail([agent({ id: 1 })], all, 5).map((a) => a.id)).toEqual(
      [1, 5],
    );
  });

  it("does not duplicate the current agent when already pinned", () => {
    expect(buildAgentRail([agent({ id: 5 })], all, 5).map((a) => a.id)).toEqual(
      [5],
    );
  });

  it("never appends the default agent as current", () => {
    expect(
      buildAgentRail([agent({ id: 1 })], all, DEFAULT_AGENT_ID).map(
        (a) => a.id,
      ),
    ).toEqual([1]);
  });
});

describe("splitAgentsForGallery", () => {
  const agents = [
    defaultAgent, // builtin → excluded
    agent({ id: 1, name: "Writer", installation_policy: "DEFAULT" }),
    agent({ id: 4, name: "Coder", installation_policy: "REQUIRED" }),
    agent({ id: 2, name: "Analyst", installation_policy: "AVAILABLE" }),
    agent({ id: 7, name: "Researcher", installation_policy: "AVAILABLE" }),
  ];

  it("splits recommended/all, excludes builtins, sorts each by descending id", () => {
    const { recommended, all } = splitAgentsForGallery(agents, "");
    expect(recommended.map((a) => a.id)).toEqual([4, 1]);
    expect(all.map((a) => a.id)).toEqual([7, 2]);
  });

  it("filters by search across name and labels", () => {
    const withLabel = agent({
      id: 9,
      name: "Support",
      labels: [{ id: 1, name: "Billing" }],
    });
    const result = splitAgentsForGallery([...agents, withLabel], "bill");
    expect(result.all.map((a) => a.id)).toEqual([9]);
    expect(result.recommended).toEqual([]);
  });
});

describe("agentMatchesSearch", () => {
  it("matches empty query, name substring, and label substring (case-insensitive)", () => {
    const a = agent({
      id: 1,
      name: "Docs Bot",
      labels: [{ id: 1, name: "HR" }],
    });
    expect(agentMatchesSearch(a, "")).toBe(true);
    expect(agentMatchesSearch(a, "docs")).toBe(true);
    expect(agentMatchesSearch(a, "hr")).toBe(true);
    expect(agentMatchesSearch(a, "finance")).toBe(false);
  });
});
