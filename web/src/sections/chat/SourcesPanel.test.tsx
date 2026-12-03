import { act, render, screen } from "@tests/setup/test-utils";
import { upsertMessages } from "@/app/app/services/messageTree";
import { PacketType } from "@/app/app/services/streamingModels";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import type { Message } from "@/app/app/types";
import { ChatFileType } from "@/app/app/types";
import { ValidSources } from "@/lib/connectors/types/source";
import type { OnyxDocument } from "@/lib/search/types";
import { SourcesPanel } from "@/sections/chat/SourcesPanel";
import { timeAgo } from "@opal/time";

const SESSION_ID = "session-1";

function sourceDocument(id: string, title: string): OnyxDocument {
  return {
    document_id: id,
    semantic_identifier: title,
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
}

function seed() {
  const question: Message = {
    nodeId: 1,
    parentNodeId: null,
    type: "user",
    message: "Why did the price change?",
    files: [
      {
        id: "file-1",
        type: ChatFileType.DOCUMENT,
        name: "notes.pdf",
        user_file_id: "user-file-1",
      },
    ],
    toolCall: null,
    packets: [],
  };
  const placement = { turn_index: 0, tab_index: 0 };
  const answer: Message = {
    nodeId: 2,
    parentNodeId: 1,
    type: "assistant",
    message: "",
    files: [],
    toolCall: null,
    documents: [
      sourceDocument("found", "Onboarding guide"),
      sourceDocument("second", "Board update"),
      sourceDocument("first", "Pricing decision"),
    ],
    packets: [
      {
        placement,
        obj: {
          type: PacketType.CITATION_INFO,
          citation_number: 1,
          document_id: "first",
        },
      },
      {
        placement,
        obj: {
          type: PacketType.CITATION_INFO,
          citation_number: 2,
          document_id: "second",
        },
      },
    ],
  };
  const store = useChatSessionStore.getState();
  store.createSession(SESSION_ID, {
    messageTree: upsertMessages(new Map(), [question, answer], true),
  });
  store.setCurrentSession(SESSION_ID);
  store.updateCurrentSelectedNodeForDocDisplay(2);
}

afterEach(() => {
  useChatSessionStore.setState({ currentSessionId: null, sessions: new Map() });
});

test("lists the cited documents in citation order, then the others, then the attached files", () => {
  seed();
  const present = jest.fn();
  render(<SourcesPanel setPresentingDocument={present} />);

  const order = [
    "Cited",
    "Pricing decision",
    "Board update",
    "Also found",
    "Onboarding guide",
    "Attached files",
    "notes.pdf",
  ].map((text) => screen.getByText(text));
  for (const [index, element] of order.slice(1).entries())
    expect(
      order[index]!.compareDocumentPosition(element) &
        Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy();

  // A document without a link opens its preview
  act(() => screen.getByRole("button", { name: /Pricing decision/ }).click());
  expect(present).toHaveBeenLastCalledWith(
    expect.objectContaining({ document_id: "first" })
  );
  act(() => screen.getByRole("button", { name: /notes\.pdf/ }).click());
  expect(present).toHaveBeenLastCalledWith({
    document_id: "file-1",
    semantic_identifier: "notes.pdf",
  });
});

test("a row shows the title and details, not the document's text, and the search matches only what shows", () => {
  seed();
  const store = useChatSessionStore.getState();
  const tree = store.sessions.get(SESSION_ID)!.messageTree;
  store.updateSessionData(SESSION_ID, {
    messageTree: new Map(tree).set(2, {
      ...tree.get(2)!,
      documents: [
        {
          ...sourceDocument("first", "Pricing decision"),
          blurb: "Get your laptop first.",
          match_highlights: ["The Team <hi>price</hi> rose."],
        },
      ],
    }),
  });
  render(<SourcesPanel setPresentingDocument={jest.fn()} />);

  expect(screen.getByText("Pricing decision")).toBeVisible();
  expect(screen.queryByText(/laptop|price rose/)).toBeNull();

  act(() =>
    useChatSessionStore
      .getState()
      .updateCurrentRightPanel({ type: "setSourcesSearch", search: "laptop" })
  );
  expect(screen.queryByText("Pricing decision")).toBeNull();
});

test("the Sources search and the source filter narrow the list", async () => {
  seed();
  const store = useChatSessionStore.getState();
  const tree = store.sessions.get(SESSION_ID)!.messageTree;
  store.updateSessionData(SESSION_ID, {
    messageTree: new Map(tree).set(2, {
      ...tree.get(2)!,
      documents: [
        sourceDocument("first", "Pricing decision"),
        {
          ...sourceDocument("second", "#pricing-launch thread"),
          source_type: ValidSources.Slack,
          metadata: {
            channel: "pricing-launch",
            from: "rachel.kim@lumora.example",
          },
        },
        sourceDocument("found", "Onboarding guide"),
      ],
    }),
  });
  render(<SourcesPanel setPresentingDocument={jest.fn()} />);

  // A connector's metadata shows in the row's details, as text: an address
  // inside the row's button is no link
  expect(screen.getByText(/channel: pricing-launch/)).toBeVisible();
  expect(screen.getByText(/from: rachel\.kim@lumora\.example/)).toBeVisible();
  expect(screen.queryByRole("link")).toBeNull();

  act(() =>
    useChatSessionStore
      .getState()
      .updateCurrentRightPanel({ type: "setSourcesSearch", search: "PRICING" })
  );
  expect(screen.getByText("Pricing decision")).toBeVisible();
  expect(screen.getByText("#pricing-launch thread")).toBeVisible();
  expect(screen.queryByText("Onboarding guide")).toBeNull();
  // Attached files that do not match leave too
  expect(screen.queryByText("notes.pdf")).toBeNull();

  await act(async () =>
    screen.getByRole("button", { name: /All sources/ }).click()
  );
  await act(async () => screen.getByRole("option", { name: /Slack/ }).click());
  expect(screen.queryByText("Pricing decision")).toBeNull();
  expect(screen.getByText("#pricing-launch thread")).toBeVisible();

  act(() =>
    useChatSessionStore
      .getState()
      .updateCurrentRightPanel({ type: "setSourcesSearch", search: "nothing" })
  );
  expect(screen.getByText("No sources match.")).toBeVisible();
});

test("a connector filter with no documents in this answer hides none of them", () => {
  seed();
  act(() =>
    useChatSessionStore.getState().updateCurrentRightPanel({
      type: "setSourcesConnectors",
      connectors: [ValidSources.Slack],
    })
  );
  render(<SourcesPanel setPresentingDocument={jest.fn()} />);

  // This answer has no Slack documents: the filter does not apply
  expect(screen.getByText("Pricing decision")).toBeVisible();
  expect(screen.getByRole("button", { name: /All sources/ })).toBeVisible();
});

test("a document indexed through several connectors shows under each of them", async () => {
  seed();
  const store = useChatSessionStore.getState();
  const tree = store.sessions.get(SESSION_ID)!.messageTree;
  store.updateSessionData(SESSION_ID, {
    messageTree: new Map(tree).set(2, {
      ...tree.get(2)!,
      documents: [
        sourceDocument("first", "Pricing decision"),
        {
          ...sourceDocument("second", "Board update"),
          source_type: ValidSources.GoogleDrive,
          source_types: [ValidSources.GoogleDrive, ValidSources.Sharepoint],
        },
      ],
    }),
  });
  render(<SourcesPanel setPresentingDocument={jest.fn()} />);

  await act(async () =>
    screen.getByRole("button", { name: /All sources/ }).click()
  );
  await act(async () =>
    screen.getByRole("option", { name: /SharePoint/ }).click()
  );
  expect(screen.getByText("Board update")).toBeVisible();
  expect(screen.queryByText("Pricing decision")).toBeNull();
});

test("the search matches the ID that a row without a name shows as its title", () => {
  seed();
  const store = useChatSessionStore.getState();
  const tree = store.sessions.get(SESSION_ID)!.messageTree;
  store.updateSessionData(SESSION_ID, {
    messageTree: new Map(tree).set(2, {
      ...tree.get(2)!,
      documents: [
        sourceDocument("first", "Pricing decision"),
        { ...sourceDocument("untitled-doc-7", ""), semantic_identifier: "" },
      ],
    }),
  });
  render(<SourcesPanel setPresentingDocument={jest.fn()} />);

  act(() =>
    useChatSessionStore.getState().updateCurrentRightPanel({
      type: "setSourcesSearch",
      search: "untitled-doc",
    })
  );
  expect(screen.getByText("untitled-doc-7")).toBeVisible();
  expect(screen.queryByText("Pricing decision")).toBeNull();
});

test("the search matches the age that a row shows", () => {
  seed();
  const store = useChatSessionStore.getState();
  const tree = store.sessions.get(SESSION_ID)!.messageTree;
  const hoursAgo = new Date(Date.now() - 3 * 60 * 60 * 1000).toISOString();
  store.updateSessionData(SESSION_ID, {
    messageTree: new Map(tree).set(2, {
      ...tree.get(2)!,
      documents: [
        sourceDocument("first", "Pricing decision"),
        { ...sourceDocument("second", "Board update"), updated_at: hoursAgo },
      ],
    }),
  });
  render(<SourcesPanel setPresentingDocument={jest.fn()} />);
  const shownAge = timeAgo(hoursAgo, "en");
  if (shownAge === null) throw new Error("The row shows no age");
  expect(screen.getByText(new RegExp(shownAge))).toBeVisible();

  act(() =>
    useChatSessionStore.getState().updateCurrentRightPanel({
      type: "setSourcesSearch",
      search: shownAge,
    })
  );
  expect(screen.getByText("Board update")).toBeVisible();
  expect(screen.queryByText("Pricing decision")).toBeNull();
});

test("a row shows the age that the search matched, also after the age changes", () => {
  jest.useFakeTimers({ now: new Date("2026-07-28T12:00:00Z") });
  try {
    seed();
    const store = useChatSessionStore.getState();
    const tree = store.sessions.get(SESSION_ID)!.messageTree;
    const updated = "2026-07-28T11:01:00Z";
    store.updateSessionData(SESSION_ID, {
      messageTree: new Map(tree).set(2, {
        ...tree.get(2)!,
        documents: [
          { ...sourceDocument("second", "Board update"), updated_at: updated },
        ],
      }),
    });
    render(<SourcesPanel setPresentingDocument={jest.fn()} />);
    const before = timeAgo(updated, "en");
    jest.setSystemTime(new Date("2026-07-28T12:30:00Z"));
    const after = timeAgo(updated, "en");
    if (before === null || after === null || before === after)
      throw new Error("The age must change over the half hour");

    act(() =>
      useChatSessionStore.getState().updateCurrentRightPanel({
        type: "setSourcesSearch",
        search: after,
      })
    );
    expect(screen.getByText(new RegExp(after))).toBeVisible();
  } finally {
    jest.useRealTimers();
  }
});
