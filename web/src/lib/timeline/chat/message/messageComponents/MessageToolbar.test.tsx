import { act, render, screen, within } from "@tests/setup/test-utils";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import type { Message } from "@/app/app/types";
import { ValidSources } from "@/lib/connectors/types/source";
import type { LlmManager } from "@/lib/hooks";
import type { OnyxDocument } from "@/lib/search/types";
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

const CITED: OnyxDocument = {
  document_id: "doc-1",
  semantic_identifier: "Pricing decision",
  link: "",
  source_type: ValidSources.File,
  blurb: "",
  boost: 0,
  hidden: false,
  score: 1,
  chunk_ind: 0,
  match_highlights: [],
  metadata: {},
  updated_at: null,
  is_internet: false,
};

function sourcesPanel() {
  return useChatSessionStore.getState().sessions.get("session")!.rightPanel;
}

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
      checklist={null}
      nodeId={2}
      includeMessageSwitcher={false}
      currentMessageInd={undefined}
      getPreviousMessage={() => undefined}
      getNextMessage={() => undefined}
      getCopyContent={() => ({ html: "", text: "" })}
      getSpokenText={() => ""}
      llmManager={null}
      citations={[{ citation_num: 1, document_id: CITED.document_id }]}
      documentMap={new Map([[CITED.document_id, CITED]])}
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

test("reopens the checklist saved on this response", async () => {
  renderToolbar({
    checklist: [{ step: "Verify sources", status: "completed" }],
  });
  act(() => screen.getByRole("button", { name: "Checklist" }).click());
  expect(await screen.findByText("Verify sources · Completed")).toBeVisible();
});

test("the Sources button keeps an answer's filters when it closes and opens that answer again", () => {
  renderToolbar();
  const sourcesButton = () => screen.getByRole("button", { name: "Sources" });

  act(() => sourcesButton().click());
  expect(sourcesButton()).toHaveAttribute("aria-expanded", "true");
  act(() =>
    useChatSessionStore
      .getState()
      .updateCurrentRightPanel({ type: "setSourcesSearch", search: "pricing" })
  );

  act(() => sourcesButton().click());
  expect(sourcesButton()).toHaveAttribute("aria-expanded", "false");
  act(() => sourcesButton().click());
  expect(sourcesButton()).toHaveAttribute("aria-expanded", "true");
  expect(sourcesPanel().sourcesSearch).toBe("pricing");
});

test("the regenerate button is the toolbar's last control, after Sources", () => {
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
  expect(buttons.at(-2)).toBe(screen.getByRole("button", { name: "Sources" }));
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

test("the read-only model label is the toolbar's last control, after Sources", () => {
  renderToolbar({ currentModelName: "GPT-5" });
  const buttons = toolbarButtons();

  expect(buttons.at(-1)).toHaveTextContent("GPT-5");
  expect(buttons.at(-2)).toBe(screen.getByRole("button", { name: "Sources" }));
});

test("feedback exposes the saved vote and the branch endpoints disable only the unavailable direction", () => {
  renderToolbar({
    currentFeedback: "like",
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
