import { act, render, screen } from "@tests/setup/test-utils";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import { ValidSources } from "@/lib/connectors/types/source";
import type { OnyxDocument } from "@/lib/search/types";
import MessageToolbar from "@/lib/timeline/chat/message/messageComponents/MessageToolbar";

jest.mock("@/lib/languageModels/hooks", () => ({
  useLanguageModels: () => ({ llmProviders: [] }),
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

beforeEach(() => {
  useChatSessionStore.setState({ sessions: new Map(), currentSessionId: null });
  useChatSessionStore.getState().createSession("session", { incognito: false });
  useChatSessionStore.getState().setCurrentSession("session");
});

test("the Sources button keeps an answer's filters when it closes and opens that answer again", () => {
  render(
    <MessageToolbar
      nodeId={2}
      includeMessageSwitcher={false}
      currentMessageInd={undefined}
      getPreviousMessage={() => undefined}
      getNextMessage={() => undefined}
      rawPackets={[]}
      answerRefs={{ current: [] }}
      llmManager={null}
      citations={[{ citation_num: 1, document_id: CITED.document_id }]}
      documentMap={new Map([[CITED.document_id, CITED]])}
    />
  );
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
