import { renderHook } from "@tests/setup/test-utils";
import { useAgentActions } from "@/sections/agents/AgentActions";
import type { MinimalAgent } from "@/lib/agents/types";
import type { Placement } from "@/lib/customize/placement";
import { setAgentEnabled } from "@/lib/agents/svc";

const mockTogglePinnedAgent = jest.fn(async () => {});
const mockOpenAgent = jest.fn();
jest.mock("@/lib/agents/hooks", () => ({
  useAgentStates: () => ({ refresh: jest.fn(async () => {}) }),
  usePinnedAgents: () => ({
    pinnedAgents: [],
    togglePinnedAgent: mockTogglePinnedAgent,
    canWritePins: true,
    dropCachedPin: jest.fn(),
  }),
}));
jest.mock("@/lib/agents/svc", () => ({ setAgentEnabled: jest.fn() }));
jest.mock("@/lib/navigation/hooks", () => ({
  useAppPosition: () => ({ openAgent: mockOpenAgent }),
}));
jest.mock("@/lib/customize/hooks", () => ({ usePanel: () => ({}) }));
jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({ refreshUser: jest.fn() }),
}));

test("Chat on an agent that is off and not pinned opens it and changes nothing", () => {
  const agent = { id: 12, name: "Off agent" } as unknown as MinimalAgent;
  const placement = { primary: "enable", notes: [] } as unknown as Placement;
  const { result } = renderHook(() => useAgentActions(agent, placement));

  result.current.startChat();

  expect(mockOpenAgent).toHaveBeenCalledWith(12);
  expect(mockTogglePinnedAgent).not.toHaveBeenCalled();
  expect(setAgentEnabled).not.toHaveBeenCalled();
});
