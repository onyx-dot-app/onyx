import { expect, jest, test } from "@jest/globals";
import { render } from "@testing-library/react-native";
import { type ReactNode } from "react";

import { ChatSurface } from "../ChatSurface";
import { WidgetSendContext as mockWidgetSendContext } from "../widgets/WidgetSendContext";

let mockSend: (text: string) => Promise<boolean>;
const mockSubmit = jest.fn<() => Promise<boolean>>().mockResolvedValue(true);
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
jest.mock("@/api/chat/agents", () => ({ useAgents: () => ({ agents: [] }) }));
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

test("a visual sends with the starter's attachments and tool settings only while the chat is ready", async () => {
  const view = render(<ChatSurface />);
  expect(await mockSend("Compare")).toBe(true);
  expect(mockSubmit).toHaveBeenCalledWith(
    "Compare",
    mockDraft.descriptors,
    mockDraft.consumeAttachments,
    { deepResearch: true },
    expect.any(Function),
  );
  mockChatState = "streaming";
  view.rerender(<ChatSurface />);
  expect(await mockSend("Compare")).toBe(false);
  mockChatState = "input";
  mockDraft.hasBlockingFiles = true;
  view.rerender(<ChatSurface />);
  expect(await mockSend("Compare")).toBe(false);
  expect(mockSubmit).toHaveBeenCalledTimes(1);
});
