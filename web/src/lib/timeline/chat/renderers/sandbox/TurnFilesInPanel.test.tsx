import { render } from "@tests/setup/test-utils";
import type { GroupedPacket } from "@/lib/timeline/chat/hooks/packetProcessor";
import { TurnFilesInPanel } from "@/lib/timeline/chat/renderers/sandbox/TurnFilesInPanel";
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
  documentDraftNodeId,
  getDocumentDraft,
} from "@/lib/chat/documentDrafts";

const placement = { turn_index: 2, tab_index: 0 };
// The panel gives focus once per turn, so each test has its own message
let NODE_ID = 7;
let DRAFT_ID = `chat-1:${NODE_ID}:2-0`;
beforeEach(() => {
  NODE_ID += 10;
  DRAFT_ID = `chat-1:${NODE_ID}:2-0`;
});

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
    addFile: jest.fn(),
  };
}

function groupOf(packets: PublishFilesToolPacket[], turn = 2): GroupedPacket {
  return {
    turn_index: turn,
    tab_index: 0,
    packets,
    nestedCalls: [],
    streamPackets: packets,
    codeMode: null,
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
        <TurnFilesInPanel groups={[groupOf(shown)]} saved={stopped} />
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
    focus: true,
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

test("a message that unmounts while its document streams keeps the draft text until the write ends", () => {
  const value = panel();
  const { unmount } = renderCard(value, STREAMED);
  unmount();
  expect(getDocumentDraft(DRAFT_ID)?.text).toBe("# Duck\n\nA duck.");
  expect(value.settleDraft).not.toHaveBeenCalled();

  renderCard(value, [...STREAMED, ...SAVED_PACKETS]);
  expect(value.settleDraft).toHaveBeenCalledWith(DRAFT_ID, SAVED);
  expect(getDocumentDraft(DRAFT_ID)).toBeUndefined();
});

test("a message that mounts after its write ended settles the draft tab an earlier mount showed", () => {
  const value = panel();
  renderCard(value, [...STREAMED, ...SAVED_PACKETS]);
  expect(value.settleDraft).toHaveBeenCalledWith(DRAFT_ID, SAVED);
});

test("an older message with a call at the same place leaves the draft of a newer message", () => {
  const value = panel();
  renderCard(value, STREAMED, false, NODE_ID + 1);
  const liveId = `chat-1:${NODE_ID + 1}:2-0`;
  expect(getDocumentDraft(liveId)?.text).toBe("# Duck\n\nA duck.");

  renderCard(value, [...STREAMED, ...SAVED_PACKETS], true);
  expect(value.settleDraft).not.toHaveBeenCalledWith(liveId, SAVED);
  expect(getDocumentDraft(liveId)?.text).toBe("# Duck\n\nA duck.");
});

const OTHER: PublishedFile = {
  ...SAVED,
  file_id: "stored-2",
  name: "deck.pptx",
  artifact_id: "artifact-2",
};

function published(file: PublishedFile, turn: number) {
  const at = { turn_index: turn, tab_index: 0 };
  return [
    {
      placement: at,
      obj: {
        type: PacketType.PUBLISH_FILES_START,
        files: [{ path: file.name, title: null }],
        description: null,
      },
    },
    {
      placement: at,
      obj: { type: PacketType.PUBLISH_FILES_END, files: [file], error: null },
    },
  ] as PublishFilesToolPacket[];
}

function renderTurn(value: PublishedFilesPanel, groups: GroupedPacket[]) {
  const turn = (shown: GroupedPacket[]) => (
    <PublishedFilesPanelContext.Provider value={value}>
      <DocumentDraftMessageContext.Provider value={NODE_ID}>
        <TurnFilesInPanel groups={shown} saved={false} />
      </DocumentDraftMessageContext.Provider>
    </PublishedFilesPanelContext.Provider>
  );
  const view = render(turn(groups));
  return (next: GroupedPacket[]) => view.rerender(turn(next));
}

test("only a turn's first file shows; later files only add their tabs", () => {
  const value = panel();
  const first = groupOf(published(SAVED, 1), 1);
  const update = renderTurn(value, [first]);
  expect(value.openFile).toHaveBeenCalledWith(SAVED);

  update([first, groupOf(published(OTHER, 3), 3)]);
  expect(value.openFile).toHaveBeenCalledTimes(1);
  expect(value.addFile).toHaveBeenCalledWith(OTHER);
});

test("a document after the turn's first file streams in a tab that does not show", () => {
  const value = panel();
  const first = groupOf(published(OTHER, 1), 1);
  const update = renderTurn(value, [first]);
  update([first, groupOf(STREAMED)]);
  expect(value.showDraft).toHaveBeenCalledWith({
    id: DRAFT_ID,
    name: "duck.md",
    fileId: null,
    focus: false,
  });
});

test("a file that a program publishes shows", () => {
  const value = panel();
  renderTurn(value, [
    {
      ...groupOf([], 1),
      nestedCalls: [
        { subTurnIndex: 0, packets: published(OTHER, 1), complete: true },
      ],
    },
  ]);
  expect(value.openFile).toHaveBeenCalledWith(OTHER);
});

test("a live turn that publishes and ends in one render still shows its file", () => {
  const value = panel();
  const { update } = renderCard(value, []);
  update(SAVED_PACKETS, true);
  expect(value.openFile).toHaveBeenCalledTimes(1);
  expect(value.openFile).toHaveBeenCalledWith(SAVED);
});

test("each file of one publish gets a tab, and the first shows", () => {
  const value = panel();
  renderCard(value, [
    {
      placement,
      obj: {
        type: PacketType.PUBLISH_FILES_START,
        files: [
          { path: "duck.md", title: null },
          { path: "goose.md", title: null },
        ],
        description: null,
      },
    },
    {
      placement,
      obj: {
        type: PacketType.PUBLISH_FILES_END,
        files: [SAVED, OTHER],
        error: null,
      },
    },
  ]);
  expect(value.openFile).toHaveBeenCalledTimes(1);
  expect(value.openFile).toHaveBeenCalledWith(SAVED);
  expect(value.addFile).toHaveBeenCalledTimes(1);
  expect(value.addFile).toHaveBeenCalledWith(OTHER);
});

test("a document's tab opens once its name is whole", () => {
  const value = panel();
  const { update } = renderCard(value, [delta({ name: "du" })]);
  expect(value.showDraft).not.toHaveBeenCalled();
  update([delta({ name: "du" }), delta({ name: "ck.md", content: "# Du" })]);
  expect(value.showDraft).toHaveBeenCalledWith(
    expect.objectContaining({ name: "duck.md" })
  );
});

test("a message keeps its draft node when a saved page gives it its database ID", () => {
  expect(documentDraftNodeId(-5, undefined)).toBe(-5);
  expect(documentDraftNodeId(-5, 9001)).toBe(-5);
  expect(documentDraftNodeId(9001, 9001)).toBe(-5);
  expect(documentDraftNodeId(9002, 9002)).toBe(9002);
});

test("two document writes of one program each keep their own draft", () => {
  const value = panel();
  const nested = (subTurnIndex: number, packets: PublishFilesToolPacket[]) => ({
    subTurnIndex,
    packets,
    complete: false,
  });
  const program = (first: PublishFilesToolPacket[]) => (
    <PublishedFilesPanelContext.Provider value={value}>
      <DocumentDraftMessageContext.Provider value={NODE_ID}>
        <TurnFilesInPanel
          groups={[
            {
              ...groupOf([]),
              nestedCalls: [
                nested(0, first),
                nested(1, [delta({ name: "goose.md", content: "# Goose" })]),
              ],
            },
          ]}
          saved={false}
        />
      </DocumentDraftMessageContext.Provider>
    </PublishedFilesPanelContext.Provider>
  );
  const duck = [delta({ name: "duck.md", content: "# Duck" })];
  const { rerender } = render(program(duck));
  expect(getDocumentDraft(`${DRAFT_ID}-0`)?.text).toBe("# Duck");
  expect(getDocumentDraft(`${DRAFT_ID}-1`)?.text).toBe("# Goose");

  rerender(
    program([
      ...duck,
      {
        placement,
        obj: {
          type: PacketType.PUBLISH_FILES_END,
          files: [SAVED],
          error: null,
        },
      },
    ])
  );
  expect(value.settleDraft).toHaveBeenCalledTimes(1);
  expect(value.settleDraft).toHaveBeenCalledWith(`${DRAFT_ID}-0`, SAVED);
  expect(getDocumentDraft(`${DRAFT_ID}-1`)?.text).toBe("# Goose");
});
