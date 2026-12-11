import { expect, it, jest } from "@jest/globals";
import type { Mock } from "jest-mock";
import type { ChatGoal } from "@onyx-ai/shared/contracts";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react-native";

import { apiFetch } from "@/api/client";
import { getChatSessionStatus } from "@/api/chat/sessions";
import { ChatActivity } from "@/components/chat/ChatActivity";
import { watchBackgroundAgents } from "@/hooks/useChatSessionController";
import { useSession } from "@/state/session";

jest.mock("expo-router", () => ({ router: {} }));
jest.mock("@/state/storage");
jest.mock("@/api/client", () => ({ apiFetch: jest.fn() }));
jest.mock("@/api/chat/sessions", () => ({
  ...jest.requireActual<typeof import("@/api/chat/sessions")>(
    "@/api/chat/sessions",
  ),
  getChatSessionStatus: jest.fn(),
}));
jest.mock("@/hooks/useChatSessionController", () => ({
  watchBackgroundAgents: jest.fn(),
}));
// Present the sheet synchronously without mounting a second native modal root.
jest.mock("@/components/ui/sheet", () => ({
  Sheet: ({ visible, children }: import("@/components/ui/sheet").SheetProps) =>
    visible ? children : null,
}));

it("resumes a paused goal from Activity and follows its progress", async () => {
  useSession.setState({ serverUrl: "https://example.org" });
  const goal: ChatGoal = {
    id: "goal",
    chat_session_id: "chat",
    origin_message_id: 2,
    tip_message_id: 2,
    objective: "Verify every source",
    status: "paused",
    revision: 2,
    token_budget: 1000,
    tokens_used: 100,
    reason: null,
    evidence: [],
  };
  const status = { is_processing: false, latest_response_id: 2, goal };
  let saved = status;
  jest.mocked(getChatSessionStatus).mockImplementation(async () => saved);
  (apiFetch as Mock<() => Promise<ChatGoal>>).mockImplementation(async () => {
    saved = { ...status, goal: { ...goal, revision: 3, status: "active" } };
    return saved.goal;
  });
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: Infinity } },
  });
  const view = render(
    <QueryClientProvider client={client}>
      <ChatActivity sessionId="chat" messages={[]} replying={false} />
    </QueryClientProvider>,
  );
  fireEvent.press(await screen.findByLabelText("Activity"));
  expect(screen.getByText("Verify every source")).toBeTruthy();
  fireEvent.press(screen.getByText("Resume"));
  await waitFor(() =>
    expect(watchBackgroundAgents).toHaveBeenCalledWith(
      "chat",
      "https://example.org",
      client,
    ),
  );
  expect(apiFetch).toHaveBeenCalledWith("/chat/chat-session/chat/goal", {
    method: "PATCH",
    timeoutMs: 10_000,
    body: { goal_id: "goal", revision: 2, message_id: 2, action: "resume" },
  });
  view.unmount();
  client.clear();
});
