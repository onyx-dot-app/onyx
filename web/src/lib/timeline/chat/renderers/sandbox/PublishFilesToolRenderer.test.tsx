import { render } from "@tests/setup/test-utils";
import { PublishFilesToolRenderer } from "@/lib/timeline/chat/renderers/sandbox/PublishFilesToolRenderer";
import { RenderType } from "@/lib/timeline/chat/message/messageComponents/types";
import {
  LIBRARY_WRITE_TOOL_TYPE,
  PacketType,
  type PublishedFile,
  type PublishFilesToolPacket,
} from "@/app/app/services/streamingModels";
import {
  PublishedFilesPanelContext,
  type PublishedFilesPanel,
} from "@/lib/chat/filesPanel";
import {
  DocumentDraftMessageContext,
  getDocumentDraft,
} from "@/lib/chat/documentDrafts";

const placement = { turn_index: 2, tab_index: 0 };
const NODE_ID = 7;
const DRAFT_ID = `chat-1:${NODE_ID}:2:0:`;

const SAVED: PublishedFile = {
  file_id: "stored-1",
  name: "duck.md",
  title: null,
  path: "/w/duck.md",
  display_path: "duck.md",
  size: 16,
  mime_type: "text/markdown",
  artifact_id: "artifact-1",
  version: 1,
  thumbnail_file_id: null,
  chat_id: "chat-1",
};

function delta(deltas: Record<string, string>): PublishFilesToolPacket {
  return {
    placement,
    obj: {
      type: PacketType.TOOL_CALL_ARGUMENT_DELTA,
      tool_type: LIBRARY_WRITE_TOOL_TYPE,
      tool_id: "",
      argument_deltas: deltas,
    },
  };
}

const STREAMED = [
  delta({ name: "duck.md", content: "# Du" }),
  delta({ content: "ck\n\nA duck." }),
];

function panel(): PublishedFilesPanel {
  return {
    chatId: "chat-1",
    openFile: jest.fn(),
    showFiles: jest.fn(),
    showDraft: jest.fn(() => true),
    settleDraft: jest.fn(),
  };
}

function renderCard(
  value: PublishedFilesPanel,
  packets: PublishFilesToolPacket[],
  stopPacketSeen = false,
  nodeId = NODE_ID
) {
  const card = (shown: PublishFilesToolPacket[], stopped = stopPacketSeen) => (
    <PublishedFilesPanelContext.Provider value={value}>
      <DocumentDraftMessageContext.Provider value={nodeId}>
        <PublishFilesToolRenderer
          packets={shown}
          nestedCalls={[]}
          state={{}}
          onComplete={() => {}}
          renderType={RenderType.FULL}
          animate={false}
          stopPacketSeen={stopped}
        >
          {(results) => <section>{results[0]?.content}</section>}
        </PublishFilesToolRenderer>
      </DocumentDraftMessageContext.Provider>
    </PublishedFilesPanelContext.Provider>
  );
  const view = render(card(packets));
  return {
    ...view,
    update: (next: PublishFilesToolPacket[], stopped?: boolean) =>
      view.rerender(card(next, stopped)),
  };
}

test("a document shows in the panel while it streams, then its saved file takes the tab", () => {
  const value = panel();
  const { update } = renderCard(value, STREAMED.slice(0, 1));
  expect(value.showDraft).toHaveBeenCalledWith({
    id: DRAFT_ID,
    name: "duck.md",
    fileId: null,
  });
  update(STREAMED);
  expect(value.showDraft).toHaveBeenCalledTimes(1);
  expect(getDocumentDraft(DRAFT_ID)?.text).toBe("# Duck\n\nA duck.");

  update([
    ...STREAMED,
    {
      placement,
      obj: {
        type: PacketType.PUBLISH_FILES_START,
        files: [{ path: "duck.md", title: null }],
        description: null,
      },
    },
    {
      placement,
      obj: {
        type: PacketType.PUBLISH_FILES_END,
        files: [SAVED],
        error: null,
      },
    },
  ]);
  expect(value.settleDraft).toHaveBeenCalledWith(DRAFT_ID, SAVED);
  expect(getDocumentDraft(DRAFT_ID)).toBeUndefined();
});

const SAVED_PACKETS: PublishFilesToolPacket[] = [
  {
    placement,
    obj: {
      type: PacketType.PUBLISH_FILES_START,
      files: [{ path: "duck.md", title: null }],
      description: null,
    },
  },
  {
    placement,
    obj: { type: PacketType.PUBLISH_FILES_END, files: [SAVED], error: null },
  },
];

test("a saved chat's document opens no draft and no file", () => {
  const value = panel();
  renderCard(value, [...STREAMED, ...SAVED_PACKETS], true);
  expect(value.showDraft).not.toHaveBeenCalled();
  expect(value.openFile).not.toHaveBeenCalled();
});

test("a live document that streams and saves in one render opens its saved file", () => {
  const value = panel();
  const { update } = renderCard(value, [...STREAMED, ...SAVED_PACKETS]);
  expect(value.openFile).toHaveBeenCalledWith(SAVED);
  update([...STREAMED, ...SAVED_PACKETS]);
  expect(value.openFile).toHaveBeenCalledTimes(1);
});

test("a live new version that the panel cannot name opens its saved file", () => {
  const value = { ...panel(), showDraft: jest.fn(() => false) };
  const { update } = renderCard(value, [
    delta({ file: "artifact-1", content: "# Duck v2" }),
  ]);
  expect(value.openFile).not.toHaveBeenCalled();
  update([
    delta({ file: "artifact-1", content: "# Duck v2" }),
    ...SAVED_PACKETS,
  ]);
  expect(value.openFile).toHaveBeenCalledWith(SAVED);
  expect(value.settleDraft).not.toHaveBeenCalled();
});

const NEW_VERSION = [delta({ file: "artifact-1", content: "# Duck" })];

test("a new version that saved nothing closes its draft tab", () => {
  const value = panel();
  const { update } = renderCard(value, NEW_VERSION);
  expect(getDocumentDraft(DRAFT_ID)?.text).toBe("# Duck");

  update([
    ...NEW_VERSION,
    {
      placement,
      obj: { type: PacketType.PUBLISH_FILES_END, files: [], error: null },
    },
  ]);
  expect(value.settleDraft).toHaveBeenCalledWith(DRAFT_ID, null);
  expect(value.openFile).not.toHaveBeenCalled();
  expect(getDocumentDraft(DRAFT_ID)).toBeUndefined();
});

test("a document stopped while it streams closes its draft tab", () => {
  const value = panel();
  const { update } = renderCard(value, STREAMED);
  expect(getDocumentDraft(DRAFT_ID)?.text).toBe("# Duck\n\nA duck.");

  update(STREAMED, true);
  expect(value.settleDraft).toHaveBeenCalledWith(DRAFT_ID, null);
  expect(getDocumentDraft(DRAFT_ID)).toBeUndefined();
});

test("a card that folds away while its document streams keeps the draft text until the write ends", () => {
  const value = panel();
  const { unmount } = renderCard(value, STREAMED);
  unmount();
  expect(getDocumentDraft(DRAFT_ID)?.text).toBe("# Duck\n\nA duck.");
  expect(value.settleDraft).not.toHaveBeenCalled();

  renderCard(value, [...STREAMED, ...SAVED_PACKETS]);
  expect(value.settleDraft).toHaveBeenCalledWith(DRAFT_ID, SAVED);
  expect(getDocumentDraft(DRAFT_ID)).toBeUndefined();
});

test("a card that mounts after its write ended settles the draft tab an earlier mount showed", () => {
  const value = panel();
  renderCard(value, [...STREAMED, ...SAVED_PACKETS]);
  expect(value.settleDraft).toHaveBeenCalledWith(DRAFT_ID, SAVED);
});

test("an older card at the same place leaves the draft of a newer message", () => {
  const value = panel();
  renderCard(value, STREAMED, false, NODE_ID + 1);
  const liveId = `chat-1:${NODE_ID + 1}:2:0:`;
  expect(getDocumentDraft(liveId)?.text).toBe("# Duck\n\nA duck.");

  renderCard(value, [...STREAMED, ...SAVED_PACKETS], true);
  expect(value.settleDraft).not.toHaveBeenCalledWith(liveId, SAVED);
  expect(getDocumentDraft(liveId)?.text).toBe("# Duck\n\nA duck.");
});
