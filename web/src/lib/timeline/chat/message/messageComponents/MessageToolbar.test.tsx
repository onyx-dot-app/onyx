import {
  act,
  render,
  screen,
  setupUser,
  within,
} from "@tests/setup/test-utils";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import type { Message } from "@/app/app/types";
import type { LlmManager } from "@/lib/hooks";
import MessageToolbar from "@/lib/timeline/chat/message/messageComponents/MessageToolbar";

jest.mock("@/lib/languageModels/hooks", () => ({
  useLanguageModels: () => ({ llmProviders: [] }),
  useLanguageModelsForAgent: () => ({ llmProviders: [], isLoading: false }),
}));
jest.mock("@/providers/VoiceModeProvider", () => ({
  useVoiceMode: () => ({
    resetTTS: jest.fn(),
    streamTTS: jest.fn(),
    stopTTS: jest.fn(),
    revealedCharCount: 0,
    autoPlayback: false,
    isAudioSyncActive: false,
    activeMessageNodeId: null,
    isAwaitingAutoPlaybackStart: false,
  }),
}));
jest.mock("@/hooks/useVoiceStatus", () => ({
  useVoiceStatus: () => ({
    sttEnabled: false,
    ttsEnabled: false,
    isLoading: false,
    error: undefined,
  }),
}));

const QUESTION: Message = {
  nodeId: 1,
  messageId: 1,
  message: "What did we decide on pricing?",
  type: "user",
  files: [],
  toolCall: null,
  parentNodeId: null,
  packets: [],
};

function createLlmManager(): LlmManager {
  return {
    currentLlm: { name: "provider", provider: "openai", modelName: "gpt-5" },
    updateCurrentLlm: jest.fn(),
    temperature: 0,
    updateTemperature: jest.fn(),
    temperatureExplicitlySet: false,
    reasoningEffort: null,
    updateReasoningEffort: jest.fn(),
    hasBoundSession: true,
    persistOverrides: jest.fn(async () => {}),
    updateModelOverrideBasedOnChatSession: jest.fn(),
    imageFilesPresent: false,
    updateImageFilesPresent: jest.fn(),
    activeAgent: null,
    maxTemperature: 2,
    hasTemperatureOverride: false,
    llmProviders: [],
    modelPaging: {
      hasMore: false,
      isLoading: false,
      loadMore: jest.fn(async () => false),
      search: jest.fn(async () => false),
      searchHasMore: false,
      loadMoreSearch: jest.fn(async () => {}),
    },
    isLoadingProviders: false,
    hasAnyProvider: false,
  };
}

function renderToolbar(
  props: Partial<React.ComponentProps<typeof MessageToolbar>> = {}
) {
  render(
    <MessageToolbar
      nodeId={2}
      includeMessageSwitcher={false}
      currentMessageInd={undefined}
      getPreviousMessage={() => undefined}
      getNextMessage={() => undefined}
      getCopyContent={() => ({ html: "", text: "" })}
      getSpokenText={() => ""}
      llmManager={null}
      {...props}
    />
  );
}

function toolbarButtons() {
  return within(screen.getByTestId("AgentMessage/toolbar")).getAllByRole(
    "button"
  );
}

beforeEach(() => {
  useChatSessionStore.setState({ sessions: new Map(), currentSessionId: null });
  useChatSessionStore.getState().createSession("session", { incognito: false });
  useChatSessionStore.getState().setCurrentSession("session");
});

test("the regenerate button is the toolbar's last control", () => {
  renderToolbar({
    messageId: 2,
    parentMessage: QUESTION,
    onRegenerate: () => async () => {},
    llmManager: createLlmManager(),
  });
  const buttons = toolbarButtons();
  const regenerate = screen.getByTestId("AgentMessage/regenerate");

  expect(buttons.at(-1)).toBe(regenerate);
  expect(regenerate).toHaveAccessibleName("Regenerate");
  expect(regenerate).not.toHaveTextContent("gpt-5");
});

test("the regenerate button regenerates the response in one click", () => {
  const regenerate = jest.fn(async () => {});
  const onRegenerate = jest.fn(() => regenerate);
  renderToolbar({
    messageId: 2,
    parentMessage: QUESTION,
    onRegenerate,
    llmManager: createLlmManager(),
  });

  act(() => screen.getByTestId("AgentMessage/regenerate").click());

  expect(onRegenerate).toHaveBeenCalledWith({
    messageId: 2,
    parentMessage: QUESTION,
  });
  expect(regenerate).toHaveBeenCalledWith();
  expect(screen.queryByRole("listbox")).toBeNull();
});

test("the read-only model label is the toolbar's last control", () => {
  renderToolbar({ currentModelName: "GPT-5" });

  expect(toolbarButtons().at(-1)).toHaveTextContent("GPT-5");
});

test("with no text-to-speech model, the toolbar has no read-aloud button", () => {
  renderToolbar({ messageId: 2 });

  expect(screen.queryByTestId("AgentMessage/tts-button")).toBeNull();
});

test("a read-only toolbar offers no feedback", () => {
  renderToolbar({ messageId: 2, currentModelName: "GPT-5" });

  expect(
    screen.queryByRole("button", { name: "Good Response" })
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Bad Response" })
  ).not.toBeInTheDocument();
  expect(screen.getByTestId("AgentMessage/copy-button")).toBeInTheDocument();
});

test("feedback exposes the saved vote and the branch endpoints disable only the unavailable direction", () => {
  renderToolbar({
    currentFeedback: "like",
    llmManager: createLlmManager(),
    includeMessageSwitcher: true,
    currentMessageInd: 0,
    otherMessagesCanSwitchTo: [2, 3],
  });
  expect(
    screen.getByRole("button", { name: "Good Response", pressed: true })
  ).toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: "Bad Response", pressed: false })
  ).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Previous" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Next" })).toBeEnabled();
});

test("a named agent's toolbar ends with the link to its work", () => {
  renderToolbar({
    messageId: 9,
    llmManager: createLlmManager(),
    trailing: <button type="button">Open its work</button>,
  });
  const buttons = toolbarButtons();
  expect(buttons[0]).toBe(screen.getByTestId("AgentMessage/copy-button"));
  expect(screen.getByTestId("AgentMessage/like-button")).toBeVisible();
  expect(buttons.at(-1)).toHaveTextContent("Open its work");
});
