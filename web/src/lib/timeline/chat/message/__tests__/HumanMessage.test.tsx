import { render, screen, setupUser } from "@tests/setup/test-utils";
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
