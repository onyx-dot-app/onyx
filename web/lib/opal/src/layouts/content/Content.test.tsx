import {
  fireEvent,
  render,
  screen,
  setupUser,
  waitFor,
} from "@tests/setup/test-utils";
import { Content } from "@opal/layouts";

function renderSaving(onTitleSave: (title: string) => Promise<string | null>) {
  render(
    <>
      <Content
        font="heading-headline"
        title="Linear"
        editable
        onTitleSave={onTitleSave}
      />
      <button type="button">Elsewhere</button>
    </>
  );
}

async function openEditor(u: ReturnType<typeof setupUser>) {
  await u.click(screen.getByRole("button", { name: "Edit" }));
  return screen.getByRole("textbox", { name: "Edit" });
}

test("a title with onTitleSave opens with the cursor at the end and nothing selected", async () => {
  const u = setupUser();
  renderSaving(jest.fn().mockResolvedValue(null));
  const field = await openEditor(u);

  expect(field).toHaveFocus();
  expect(field).toHaveValue("Linear");
  expect((field as HTMLInputElement).selectionStart).toBe(6);
  expect((field as HTMLInputElement).selectionEnd).toBe(6);
  await u.keyboard(" Issues");
  expect(field).toHaveValue("Linear Issues");
});

test("Save and Enter save the trimmed title, and the field closes", async () => {
  const u = setupUser();
  const onTitleSave = jest.fn().mockResolvedValue(null);
  renderSaving(onTitleSave);
  await openEditor(u);
  await u.keyboard(" Issues ");
  await u.click(screen.getByRole("button", { name: "Save" }));

  expect(onTitleSave).toHaveBeenCalledWith("Linear Issues");
  await waitFor(() =>
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument()
  );

  // The saved title shows until the caller's data has it, so the next edit
  // starts from it.
  await openEditor(u);
  await u.keyboard(" 2{Enter}");
  expect(onTitleSave).toHaveBeenLastCalledWith("Linear Issues 2");
  await waitFor(() =>
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument()
  );
});

test("an error from the save shows under the field and keeps the typed title", async () => {
  const u = setupUser();
  const onTitleSave = jest.fn().mockResolvedValue("Enter a name.");
  renderSaving(onTitleSave);
  const field = await openEditor(u);
  await u.clear(field);
  await u.keyboard("{Enter}");

  expect(await screen.findByRole("alert")).toHaveTextContent("Enter a name.");
  expect(screen.getByRole("textbox", { name: "Edit" })).toHaveValue("");
  expect(screen.getByRole("textbox", { name: "Edit" })).toHaveFocus();
});

test("Esc during a save keeps the field open for the save's error", async () => {
  const u = setupUser();
  let answer: (error: string | null) => void = () => undefined;
  renderSaving(
    () =>
      new Promise((resolve) => {
        answer = resolve;
      })
  );
  const field = await openEditor(u);
  await u.clear(field);
  await u.keyboard("{Enter}{Escape}");
  answer("Enter a name.");

  expect(await screen.findByRole("alert")).toHaveTextContent("Enter a name.");
});

test("Enter that picks an IME candidate does not save the title", async () => {
  const u = setupUser();
  const onTitleSave = jest.fn().mockResolvedValue(null);
  renderSaving(onTitleSave);
  const field = await openEditor(u);
  await u.keyboard(" 2");

  fireEvent.keyDown(field, { key: "Enter", isComposing: true });

  expect(onTitleSave).not.toHaveBeenCalled();
  expect(field).toBeInTheDocument();
});

test("Cancel, Esc and a click outside close the field and never save", async () => {
  const u = setupUser();
  const onTitleSave = jest.fn().mockResolvedValue(null);
  renderSaving(onTitleSave);

  await openEditor(u);
  await u.keyboard(" A");
  await u.click(screen.getByRole("button", { name: "Cancel" }));
  expect(screen.queryByRole("textbox")).not.toBeInTheDocument();

  await openEditor(u);
  await u.keyboard(" B{Escape}");
  expect(screen.queryByRole("textbox")).not.toBeInTheDocument();

  await openEditor(u);
  await u.keyboard(" C");
  await u.click(screen.getByRole("button", { name: "Elsewhere" }));
  expect(screen.queryByRole("textbox")).not.toBeInTheDocument();

  expect(onTitleSave).not.toHaveBeenCalled();
  expect(screen.getByText("Linear")).toBeInTheDocument();
});

test("an unchanged title closes with no save", async () => {
  const u = setupUser();
  const onTitleSave = jest.fn().mockResolvedValue(null);
  renderSaving(onTitleSave);
  await openEditor(u);
  await u.keyboard("{Enter}");

  expect(onTitleSave).not.toHaveBeenCalled();
  expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
});
