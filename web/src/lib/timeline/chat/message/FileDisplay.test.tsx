import { render, screen, setupUser, waitFor } from "@tests/setup/test-utils";
import FileDisplay from "@/lib/timeline/chat/message/FileDisplay";
import type { LibraryMention } from "@/lib/chat/types";
import { PublishedFilesPanelContext } from "@/lib/chat/filesPanel";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import { SWR_KEYS } from "@/lib/swr-keys";

const mockGo = jest.fn();
jest.mock("@opal/navigation", () => ({
  ...jest.requireActual("@opal/navigation"),
  useNavigation: () => ({ go: mockGo }),
}));

const LIBRARY_ID = "lib-file-1";
const LIBRARY_ITEMS: LibraryMention[] = [
  { type: "library_file", artifact_id: LIBRARY_ID, name: "report.md" },
];

describe("FileDisplay, a Library file in a sent message", () => {
  let openFile: jest.Mock;
  let fetchSpy: jest.SpyInstance;

  beforeEach(() => {
    mockGo.mockReset();
    openFile = jest.fn();
    useChatSessionStore.setState({ currentSessionId: "a" });
    fetchSpy = jest.spyOn(global, "fetch").mockResolvedValue(
      new Response(JSON.stringify({ artifact_id: LIBRARY_ID }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      })
    );
  });

  afterEach(() => jest.restoreAllMocks());

  function renderFiles(withPanel: boolean) {
    render(
      <PublishedFilesPanelContext.Provider
        value={
          withPanel ? { chatId: "a", openFile, showFiles: jest.fn() } : null
        }
      >
        <FileDisplay
          files={[]}
          libraryItems={LIBRARY_ITEMS}
          setPresentingDocument={jest.fn()}
        />
      </PublishedFilesPanelContext.Provider>
    );
  }

  it("opens in the chat's panel and stays in the chat", async () => {
    const user = setupUser();
    renderFiles(true);
    await user.click(screen.getByRole("button", { name: /report\.md/ }));

    await waitFor(() =>
      expect(openFile).toHaveBeenCalledWith(
        expect.objectContaining({ artifact_id: LIBRARY_ID }),
        false
      )
    );
    expect(fetchSpy).toHaveBeenCalledWith(
      SWR_KEYS.chatArtifact(LIBRARY_ID, null)
    );
    expect(mockGo).not.toHaveBeenCalled();
  });

  it("goes to the Library page where there is no panel", async () => {
    const user = setupUser();
    renderFiles(false);
    await user.click(screen.getByRole("button", { name: /report\.md/ }));

    expect(mockGo).toHaveBeenCalledWith(`/app/library/files/${LIBRARY_ID}`);
    expect(fetchSpy).not.toHaveBeenCalled();
  });
});
