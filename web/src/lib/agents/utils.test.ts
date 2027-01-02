import { agentStillLoading, buildAgentAvatarUrl } from "@/lib/agents/utils";

test("a new avatar image gets a new URL, so a cached image does not stay", () => {
  expect(buildAgentAvatarUrl(7, "file-a")).not.toBe(
    buildAgentAvatarUrl(7, "file-b")
  );
  expect(buildAgentAvatarUrl(7, "file-a")).toBe(
    "/api/persona/7/avatar?v=file-a"
  );
});

test.each<[string, boolean, number, boolean, boolean]>([
  ["while the agents load", true, 0, false, true],
  // Default Chat off and no pin: the agent that is on comes from the states.
  ["agents loaded, their states late", false, 3, true, true],
  ["agents and states loaded", false, 3, false, false],
  // A failed or empty agent list shows that no agent is available at once,
  // also while the user (and so the states) still loads.
  ["no agents, states still loading", false, 0, true, false],
])(
  "the chat's agent is still loading: %s",
  (_, agentsLoading, agentCount, statesLoading, expected) => {
    expect(agentStillLoading(agentsLoading, agentCount, statesLoading)).toBe(
      expected
    );
  }
);
