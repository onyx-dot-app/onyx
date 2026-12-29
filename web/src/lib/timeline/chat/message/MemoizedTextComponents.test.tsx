import { vmFileUrl } from "@/lib/chat/artifactLink";
import { act, render, screen } from "@tests/setup/test-utils";
import { useCreateModal } from "@opal/components";
import userEvent from "@testing-library/user-event";
import { MemoizedAnchor } from "@/lib/timeline/chat/message/MemoizedTextComponents";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import type { ChatArtifactFile } from "@/lib/chat/publishedFiles";
import { CHAT_FILES_PANEL } from "@/sections/chat/ChatRightPanel";
import { SharedChatContext } from "@/lib/chat/sharedChat";
import { PublishedFilesPanelContext } from "@/lib/chat/filesPanel";
import { OnyxDocument } from "@/lib/search/types";
import { ValidSources } from "@/lib/connectors/types/source";
import { SWR_KEYS } from "@/lib/swr-keys";
import { DEFAULT_SETTINGS } from "@/lib/settings/hooks";
import type { LibraryFileView } from "@/lib/library/types";

const FILE_ID = "3f2a9c1e-0000-4000-8000-000000000000";
const FILE_URL = `https://onyx.example.com/api/chat/file/${FILE_ID}`;

const citedDoc: OnyxDocument = {
  document_id: "doc_abc",
  semantic_identifier: "Quarterly Report",
  link: "https://docs.example.com/report",
  source_type: ValidSources.Web,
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

describe("MemoizedAnchor", () => {
  test("an uploaded-file citation closes its dialog to show the document panel", async () => {
    const updatePresentingDocument = jest.fn();
    function TableDialog() {
      const modal = useCreateModal();
      return (
        <>
          <button onClick={() => modal.toggle(true)}>Expand table</button>
          <modal.Provider>
            <MemoizedAnchor
              updatePresentingDocument={updatePresentingDocument}
              docs={[
                { ...citedDoc, link: "", source_type: ValidSources.UserFile },
              ]}
              citations={{ 1: citedDoc.document_id }}
            >
              [1]
            </MemoizedAnchor>
          </modal.Provider>
        </>
      );
    }
    render(<TableDialog />);
    await userEvent.click(screen.getByRole("button", { name: "Expand table" }));
    await userEvent.click(
      screen.getByRole("button", { name: "Quarterly Report" })
    );
    expect(updatePresentingDocument).toHaveBeenCalledWith(
      expect.objectContaining({ document_id: citedDoc.document_id })
    );
    expect(screen.queryByText("Quarterly Report")).not.toBeInTheDocument();
  });

  test("bold-labeled chat file link opens the file preview", async () => {
    const updatePresentingDocument = jest.fn();
    render(
      <MemoizedAnchor
        href={FILE_URL}
        updatePresentingDocument={updatePresentingDocument}
      >
        <strong>Download the Word document</strong>
      </MemoizedAnchor>
    );

    const button = screen.getByRole("button", {
      name: "Download the Word document",
    });
    expect(button.querySelector("strong")).not.toBeNull();

    await userEvent.click(button);
    expect(updatePresentingDocument).toHaveBeenCalledWith({
      document_id: FILE_ID,
      semantic_identifier: "Download the Word document",
    });
  });

  test("bold-labeled external link renders as a link", () => {
    render(
      <MemoizedAnchor
        href="https://example.com/page"
        updatePresentingDocument={jest.fn()}
      >
        {[<strong key="b">Example</strong>, " page"]}
      </MemoizedAnchor>
    );

    const link = screen.getByRole("link", { name: "Example page" });
    expect(link).toHaveAttribute("href", "https://example.com/page");
  });

  test.each([ValidSources.Web, ValidSources.File])(
    "names a citation from %s by its document title",
    (sourceType) => {
      render(
        <MemoizedAnchor
          href={citedDoc.link}
          updatePresentingDocument={jest.fn()}
          docs={[{ ...citedDoc, source_type: sourceType }]}
          citations={{ 1: citedDoc.document_id }}
        >
          [1]
        </MemoizedAnchor>
      );

      expect(screen.getByText("Quarterly Report")).toBeInTheDocument();
      expect(screen.queryByRole("link")).toBeNull();
    }
  );
});

describe("MemoizedAnchor citation labels", () => {
  test("a citation with no document shows nothing", () => {
    const { container } = render(
      <MemoizedAnchor
        href="https://docs.example.com/missing"
        updatePresentingDocument={jest.fn()}
        docs={[citedDoc]}
        citations={{ 2: "doc_missing" }}
      >
        [2]
      </MemoizedAnchor>
    );

    expect(container).toBeEmptyDOMElement();
  });

  test("a link whose bracketed label holds a number stays a link", () => {
    render(
      <MemoizedAnchor
        href="https://example.com/paper"
        updatePresentingDocument={jest.fn()}
        docs={[]}
        citations={{}}
      >
        [1] Smith et al. [PDF]
      </MemoizedAnchor>
    );

    expect(
      screen.getByRole("link", { name: "[1] Smith et al. [PDF]" })
    ).toHaveAttribute("href", "https://example.com/paper");
  });
});

const ARTIFACT_ID = "5b1d2c3e-0000-4000-8000-000000000000";

// Version 1 of the artifact, in chat "a", while the chat lists only version 1
const ARTIFACT_V1: ChatArtifactFile = {
  file_id: "report-v1",
  name: "report.md",
  title: null,
  path: "/outputs/report.md",
  display_path: "report.md",
  size: 1,
  mime_type: "text/markdown",
  artifact_id: ARTIFACT_ID,
  version: 1,
  thumbnail_file_id: null,
  chat_id: "a",
  access: "owner",
  library: null,
};

const ARTIFACT_V2: ChatArtifactFile = {
  ...ARTIFACT_V1,
  file_id: "report-v2",
  version: 2,
};

describe("artifact link", () => {
  // The pending metadata requests, oldest first
  let responders: ((file: ChatArtifactFile) => void)[] = [];
  const respond = (file: ChatArtifactFile) => responders[0]?.(file);

  beforeEach(() => {
    window.sessionStorage.clear();
    useChatSessionStore.setState({
      sessions: new Map(),
      currentSessionId: "a",
    });
    useChatSessionStore.getState().createSession("a");
    useChatSessionStore.getState().createSession("b");
    responders = [];
    jest.spyOn(global, "fetch").mockImplementation(
      () =>
        new Promise((resolve) => {
          responders.push((file) =>
            resolve(new Response(JSON.stringify(file), { status: 200 }))
          );
        })
    );
  });

  afterEach(() => jest.restoreAllMocks());

  async function clickLink(href: string) {
    render(
      <PublishedFilesPanelContext.Provider
        value={{ ...CHAT_FILES_PANEL, chatId: "a" }}
      >
        <MemoizedAnchor href={href} updatePresentingDocument={jest.fn()}>
          the report
        </MemoizedAnchor>
      </PublishedFilesPanelContext.Provider>
    );
    await userEvent.click(screen.getByRole("link", { name: "the report" }));
  }

  function fileTabs(sessionId: string) {
    return useChatSessionStore
      .getState()
      .sessions.get(sessionId)
      ?.rightPanel.tabs.filter((tab) => typeof tab === "object");
  }

  test("a link that names a version opens its tab pinned to it", async () => {
    await clickLink(`https://onyx.example.com/app/artifacts/${ARTIFACT_ID}/v1`);
    await act(async () => respond(ARTIFACT_V1));
    expect(fileTabs("a")).toEqual([{ file: ARTIFACT_V1, pinned: true }]);
  });

  test.each(["outputs/report.md", "report.md", "report.pdf#page=2"])(
    "a VM file that the answer linked as %s opens from the VM in a new tab",
    (href) => {
      render(
        <PublishedFilesPanelContext.Provider
          value={{ ...CHAT_FILES_PANEL, chatId: "a" }}
        >
          <MemoizedAnchor href={href} updatePresentingDocument={jest.fn()}>
            the report
          </MemoizedAnchor>
        </PublishedFilesPanelContext.Provider>
      );
      const link = screen.getByRole("link", { name: "the report" });
      expect(link.getAttribute("href")).toBe(
        vmFileUrl({ chatSessionId: "a", path: href })
      );
      expect(link.getAttribute("target")).toBe("_blank");
    }
  );

  test.each(["outputs/report.md", "report.md"])(
    "a shared chat's answer links no VM file of the reader's own chat (%s)",
    (href) => {
      render(
        <SharedChatContext.Provider value>
          <MemoizedAnchor href={href} updatePresentingDocument={jest.fn()}>
            the report
          </MemoizedAnchor>
        </SharedChatContext.Provider>
      );
      expect(screen.getByText("the report")).toBeInTheDocument();
      expect(screen.queryByRole("link")).toBeNull();
    }
  );

  test("a link that names no version follows the newest", async () => {
    await clickLink(`https://onyx.example.com/app/artifacts/${ARTIFACT_ID}`);
    await act(async () => respond(ARTIFACT_V1));
    expect(fileTabs("a")).toEqual([{ file: ARTIFACT_V1, pinned: false }]);
  });

  test("a response after a chat switch opens nothing", async () => {
    await clickLink(`https://onyx.example.com/app/artifacts/${ARTIFACT_ID}/v1`);
    act(() => useChatSessionStore.getState().setCurrentSession("b"));
    await act(async () => respond(ARTIFACT_V1));
    expect(fileTabs("a")).toEqual([]);
    expect(fileTabs("b")).toEqual([]);
  });

  test("a slower response to an earlier click does not replace a later click's file", async () => {
    render(
      <PublishedFilesPanelContext.Provider
        value={{ ...CHAT_FILES_PANEL, chatId: "a" }}
      >
        <MemoizedAnchor
          href={`https://onyx.example.com/app/artifacts/${ARTIFACT_ID}/v1`}
          updatePresentingDocument={jest.fn()}
        >
          version 1
        </MemoizedAnchor>
        <MemoizedAnchor
          href={`https://onyx.example.com/app/artifacts/${ARTIFACT_ID}/v2`}
          updatePresentingDocument={jest.fn()}
        >
          version 2
        </MemoizedAnchor>
      </PublishedFilesPanelContext.Provider>
    );
    await userEvent.click(screen.getByRole("link", { name: "version 1" }));
    await userEvent.click(screen.getByRole("link", { name: "version 2" }));
    const [answerV1, answerV2] = responders;
    await act(async () => answerV2?.(ARTIFACT_V2));
    await act(async () => answerV1?.(ARTIFACT_V1));
    expect(fileTabs("a")).toEqual([{ file: ARTIFACT_V2, pinned: true }]);
  });
});

describe("artifact link to a Library file", () => {
  const LIBRARY_ID = "7c3e5a1b-0000-4000-8000-000000000000";
  const LIBRARY_FILE: LibraryFileView = {
    id: LIBRARY_ID,
    name: "report.md",
    folder_id: "root-1",
    newest_version: 2,
    file_id: "blob-2",
    size: 10,
    mime_type: "text/markdown",
    updated_at: "2026-11-01T12:00:00Z",
    searchable: true,
    breadcrumb: [{ id: "root-1", name: "My files" }],
    origin_chat_id: null,
    origin_chat_owned: false,
  };
  const LINK = `https://onyx.example.com/app/artifacts/${LIBRARY_ID}/v1`;
  let fetchSpy: jest.SpyInstance;

  /** The app URL that a click went to, in the history. */
  const here = () => window.location.pathname + window.location.search;

  beforeEach(() => {
    window.history.replaceState(null, "", "/app");
    fetchSpy = jest
      .spyOn(global, "fetch")
      .mockRejectedValue(new Error("no request expected"));
  });

  afterEach(() => jest.restoreAllMocks());

  /** The link in a chat whose card read `file`. */
  function renderLink(file: LibraryFileView | undefined, withPanel = true) {
    render(
      <PublishedFilesPanelContext.Provider
        value={withPanel ? { ...CHAT_FILES_PANEL, chatId: "a" } : null}
      >
        <MemoizedAnchor href={LINK} updatePresentingDocument={jest.fn()}>
          the report
        </MemoizedAnchor>
      </PublishedFilesPanelContext.Provider>,
      {
        swrConfig: {
          fallback: {
            [SWR_KEYS.settings]: {
              ...DEFAULT_SETTINGS,
              ee_features_enabled: false,
            },
          },
          provider: () =>
            new Map(
              file
                ? [
                    [
                      SWR_KEYS.chatArtifact(LIBRARY_ID, null),
                      { data: { library: file } },
                    ],
                  ]
                : []
            ),
        },
      }
    );
    return screen.getByRole("link", { name: "the report" });
  }

  test("with no panel, a plain click goes to the Library page, at the version", async () => {
    const link = renderLink(LIBRARY_FILE, false);
    await userEvent.click(link);

    expect(here()).toBe(`/app/library/files/${LIBRARY_ID}?version=1`);
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  test.each([
    ["Meta", { metaKey: true }],
    ["Control", { ctrlKey: true }],
    ["Shift", { shiftKey: true }],
    ["Alt", { altKey: true }],
  ])("a %s click keeps the link's new tab", (_key, modifier) => {
    const link = renderLink(LIBRARY_FILE);
    const click = new MouseEvent("click", {
      bubbles: true,
      cancelable: true,
      button: 0,
      ...modifier,
    });
    act(() => {
      link.dispatchEvent(click);
    });

    expect(click.defaultPrevented).toBe(false);
    expect(here()).toBe("/app");
  });

  test("a middle click keeps the link's new tab", () => {
    const link = renderLink(LIBRARY_FILE);
    const click = new MouseEvent("auxclick", {
      bubbles: true,
      cancelable: true,
      button: 1,
    });
    act(() => {
      link.dispatchEvent(click);
    });

    expect(click.defaultPrevented).toBe(false);
    expect(here()).toBe("/app");
  });

  test.each([
    ["the page read the file", LIBRARY_FILE],
    ["the page did not read the file", undefined],
  ])(
    "a plain click stays in the chat and opens the panel when %s",
    async (_case, file) => {
      const link = renderLink(file);
      await userEvent.click(link);

      expect(here()).toBe("/app");
      // The panel reads the artifact's metadata.
      expect(fetchSpy).toHaveBeenCalledWith(
        SWR_KEYS.chatArtifact(LIBRARY_ID, 1)
      );
    }
  );
});
