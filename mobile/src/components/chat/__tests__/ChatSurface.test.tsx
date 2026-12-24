import { expect, jest, test } from "@jest/globals";
import { render } from "@testing-library/react-native";
import { type ReactNode } from "react";

import type { SendResult } from "@/hooks/useChatController";
import { ChatSurface } from "../ChatSurface";
import { WidgetSendContext as mockWidgetSendContext } from "../widgets/WidgetSendContext";

let mockSend: (text: string) => Promise<SendResult>;
const mockSubmit = jest
  .fn<() => Promise<SendResult>>()
  .mockResolvedValue("accepted");
const mockDraft = {
  descriptors: [{ id: "file" }],
  consumeAttachments: jest.fn(),
  hasBlockingFiles: false,
};
let mockChatState = "input";
jest.mock("react-native-reanimated", () => {
  const { View } =
    jest.requireActual<typeof import("react-native")>("react-native");
  const transition = { duration: () => undefined };
  return {
    __esModule: true,
    default: { View },
    FadeIn: transition,
    FadeOut: transition,
    LinearTransition: transition,
  };
});
jest.mock("expo-router", () => ({
  usePathname: () => "/chat/s1",
  useGlobalSearchParams: () => ({}),
}));
jest.mock("@/api/chat/agents", () => ({
  useAgents: () => ({ agents: [], agentsReady: true }),
}));
jest.mock("@/api/chat/projects", () => ({ useProjectDetails: () => ({}) }));
jest.mock("@/api/chat/sessions", () => ({
  useChatSessions: () => ({ sessions: [] }),
}));
jest.mock("@/hooks/useChatController", () => ({
  useChatController: () => ({
    messages: [{}],
    chatState: mockChatState,
    submit: mockSubmit,
  }),
}));
jest.mock("@/hooks/useChatSessionController", () => ({
  useChatSessionController: () => {},
}));
jest.mock("@/hooks/useLiveAgent", () => ({ useLiveAgent: () => null }));
jest.mock("@/hooks/useComposerDraft", () => ({
  useComposerDraft: () => mockDraft,
}));
jest.mock("@/state/ComposerToolsProvider", () => ({
  ComposerToolsProvider: ({ children }: { children: ReactNode }) => children,
  useComposerToolsState: () => ({
    toolOptionsReady: true,
    resolveToolOptions: () => ({ deepResearch: true }),
  }),
}));
jest.mock("../ChatScreen", () => ({
  ChatScreen: ({ children }: { children: ReactNode }) => children,
}));
jest.mock("../ChatEmptyState", () => ({}));
jest.mock("../InputBar", () => ({ InputBar: () => null }));
jest.mock("../ChatSessionList", () => ({}));
jest.mock("../ProjectChatSessionList", () => ({}));
jest.mock("../ProjectContextPanel", () => ({}));
jest.mock("../MessageList", () => ({
  MessageList: () => (
    <mockWidgetSendContext.Consumer>
      {(send) => {
        mockSend = send!;
        return null;
      }}
    </mockWidgetSendContext.Consumer>
  ),
}));

test("a visual never sends or consumes the composer's staged files, including on retry", async () => {
  const view = render(<ChatSurface />);
  expect(await mockSend("Compare")).toBe("accepted");
  expect(mockSubmit).toHaveBeenCalledWith("Compare", {
    destination: "next-message",
    toolOptions: { deepResearch: true },
  });
  mockChatState = "streaming";
  view.rerender(<ChatSurface />);
  expect(await mockSend("Explain")).toBe("refused");
  expect(mockSubmit).toHaveBeenCalledTimes(1);
  mockChatState = "input";
  mockDraft.hasBlockingFiles = true;
  view.rerender(<ChatSurface />);
  expect(await mockSend("Explain")).toBe("accepted");
  expect(mockSubmit).toHaveBeenLastCalledWith("Explain", {
    destination: "next-message",
    toolOptions: { deepResearch: true },
  });
  expect(mockDraft.consumeAttachments).not.toHaveBeenCalled();
});
