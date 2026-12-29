import {
  act,
  fireEvent,
  render,
  screen,
  setupUser,
} from "@tests/setup/test-utils";
import HumanMessage from "@/lib/timeline/chat/message/HumanMessage";
import { ChatFileType } from "@/app/app/types";

test("edit hands the message, its mentions and its files to the composer", async () => {
  const onEdit = jest.fn();
  const files = [
    { id: "store-1", type: ChatFileType.PLAIN_TEXT, name: "notes.txt" },
  ];
  const mentions = [{ type: "skill" as const, name: "code-review" }];
  render(
    <HumanMessage
      content="@code-review this"
      mentions={mentions}
      files={files}
      nodeId={1}
      messageId={7}
      timeSent="2026-12-10T02:01:00Z"
      onEdit={onEdit}
      setPresentingDocument={jest.fn()}
    />
  );

  expect(
    screen.getByRole("heading", { name: "User message" })
  ).toBeInTheDocument();
  await setupUser().click(
    screen.getByRole("button", { name: "Jump to message actions" })
  );
  expect(screen.getByTestId("HumanMessage/copy-button")).toHaveFocus();
  expect(screen.getByRole("time")).toHaveAttribute(
    "datetime",
    "2026-12-10T02:01:00.000Z"
  );
  await setupUser().click(screen.getByRole("button", { name: "Edit" }));

  expect(onEdit).toHaveBeenCalledWith({
    messageId: 7,
    message: "@code-review this",
    mentions,
    files,
  });
  expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
});

test("an attached text file opens its preview through the chat's opener, not a dialog", async () => {
  const present = jest.fn();
  render(
    <HumanMessage
      content="Summarize this"
      files={[
        { id: "store-1", type: ChatFileType.PLAIN_TEXT, name: "notes.txt" },
      ]}
      nodeId={1}
      setPresentingDocument={present}
    />
  );

  await setupUser().click(
    screen.getByRole("button", { name: "Expand document" })
  );

  expect(present).toHaveBeenCalledWith({
    document_id: "store-1",
    semantic_identifier: "notes.txt",
  });
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
});

test("copying selected text keeps each mention's trigger, as the Copy button does, while the chip shows the bare name", () => {
  render(
    <HumanMessage
      content="use @code-review now"
      mentions={[{ type: "skill", name: "code-review" }]}
      nodeId={1}
      setPresentingDocument={jest.fn()}
    />
  );
  const text = screen.getByTestId("human-message-bubble").firstElementChild!;
  expect(screen.getByTestId("mention-chip")).toHaveTextContent(/^code-review$/);
  const range = document.createRange();
  range.selectNodeContents(text);
  const selection = window.getSelection();
  selection?.removeAllRanges();
  selection?.addRange(range);
  const setData = jest.fn();

  fireEvent.copy(text, { clipboardData: { setData } });

  expect(setData).toHaveBeenCalledWith("text/plain", "use @code-review now");
});

test("copying a selection that ends inside a mention copies only the selected characters", () => {
  render(
    <HumanMessage
      content="use @code-review now"
      mentions={[{ type: "skill", name: "code-review" }]}
      nodeId={1}
      setPresentingDocument={jest.fn()}
    />
  );
  const text = screen.getByTestId("human-message-bubble").firstElementChild!;
  const chipWalker = document.createTreeWalker(
    screen.getByTestId("mention-chip"),
    NodeFilter.SHOW_TEXT
  );
  const chipText = chipWalker.nextNode()!;
  const range = document.createRange();
  range.setStart(text, 0);
  range.setEnd(chipText, "code".length);
  const selection = window.getSelection();
  selection?.removeAllRanges();
  selection?.addRange(range);
  const setData = jest.fn();

  fireEvent.copy(text, { clipboardData: { setData } });

  expect(setData).toHaveBeenCalledWith("text/plain", "use code");
});

test("copying a selection that holds one whole mention and ends inside another reads the cut one as its selected characters", () => {
  render(
    <HumanMessage
      content="use @alice and @bob"
      mentions={[
        { type: "skill", name: "alice" },
        { type: "skill", name: "bob" },
      ]}
      nodeId={1}
      setPresentingDocument={jest.fn()}
    />
  );
  const text = screen.getByTestId("human-message-bubble").firstElementChild!;
  const bobText = document
    .createTreeWalker(
      screen.getAllByTestId("mention-chip")[1]!,
      NodeFilter.SHOW_TEXT
    )
    .nextNode()!;
  const range = document.createRange();
  range.setStart(text, 0);
  range.setEnd(bobText, "bo".length);
  const selection = window.getSelection();
  selection?.removeAllRanges();
  selection?.addRange(range);
  const setData = jest.fn();

  fireEvent.copy(text, { clipboardData: { setData } });

  expect(setData).toHaveBeenCalledWith("text/plain", "use @alice and bo");
});

test("renders a user fence and copies selected source with blank lines while surrounding HTML stays literal", () => {
  const source = "  a < b\n\n  c";
  const content = [
    "# Ask /review",
    "",
    "```text",
    source,
    "```",
    "",
    "  <img src=x>",
  ].join("\n");
  render(
    <HumanMessage
      content={content}
      mentions={[{ type: "skill", name: "review" }]}
      nodeId={1}
      setPresentingDocument={jest.fn()}
    />
  );
  const bubble = screen.getByTestId("human-message-bubble");
  expect(screen.getByTestId("mention-chip")).toHaveTextContent("review");
  expect(bubble.querySelector("h1, img")).toBeNull();
  expect(bubble).toHaveTextContent("<img src=x>");
  const code = bubble.querySelector("pre code");
  expect(code?.textContent).toBe(source);
  const panel = code?.closest(".opal-code-panel");
  // The heading shows without its `# `, as the input bar's Markdown.
  expect(panel?.previousElementSibling?.textContent).toBe("Ask review");
  expect(panel?.nextElementSibling?.textContent).toBe("  <img src=x>");
  const range = document.createRange();
  range.selectNodeContents(code!);
  const selection = window.getSelection();
  selection?.removeAllRanges();
  selection?.addRange(range);
  const setData = jest.fn();
  fireEvent.copy(code!, { clipboardData: { setData } });
  expect(setData).toHaveBeenCalledWith("text/plain", source);
});

test("places an unindexed mention in prose even if its name occurs first in pasted code", () => {
  render(
    <HumanMessage
      content={["```", "/review", "```", "use /review now"].join("\n")}
      mentions={[{ type: "skill", name: "review" }]}
      nodeId={1}
      setPresentingDocument={jest.fn()}
    />
  );
  expect(screen.getByTestId("mention-chip")).toHaveTextContent("review");
  expect(
    screen.getByTestId("human-message-bubble").querySelector("pre code")
  ).toHaveTextContent("/review");
});

test("uses the current branch actions when only the callbacks change", async () => {
  const props = {
    content: "question",
    nodeId: 1,
    otherMessagesCanSwitchTo: [1, 2],
    setPresentingDocument: jest.fn(),
  };
  const { rerender } = render(<HumanMessage {...props} />);
  const onMessageSelection = jest.fn();
  const stopGenerating = jest.fn();
  rerender(
    <HumanMessage
      {...props}
      onMessageSelection={onMessageSelection}
      stopGenerating={stopGenerating}
    />
  );
  await setupUser().click(screen.getByRole("button", { name: "Next" }));
  expect(onMessageSelection).toHaveBeenCalledWith(2);
  expect(stopGenerating).toHaveBeenCalledTimes(1);
});

test("a message of only a Library folder has no bubble and no Copy", async () => {
  jest
    .spyOn(global, "fetch")
    .mockImplementation(async () => new Response("{}", { status: 404 }));
  render(
    <HumanMessage
      content=""
      mentions={[
        { type: "library_folder", folder_id: "folder-1", name: "Plans" },
      ]}
      nodeId={1}
      setPresentingDocument={jest.fn()}
    />
  );
  await act(async () => {});
  expect(screen.getByText("Plans")).toBeInTheDocument();
  expect(screen.queryByTestId("human-message-bubble")).toBeNull();
  expect(screen.queryByTestId("HumanMessage/copy-button")).toBeNull();
});
