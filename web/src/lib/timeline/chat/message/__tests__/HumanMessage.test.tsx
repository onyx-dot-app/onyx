import { fireEvent, render, screen, setupUser } from "@tests/setup/test-utils";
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
      onEdit={onEdit}
      setPresentingDocument={jest.fn()}
    />
  );

  await setupUser().click(screen.getByTestId("HumanMessage/edit-button"));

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
