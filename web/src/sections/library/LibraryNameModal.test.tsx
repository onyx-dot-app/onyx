import { useCreateModal } from "@opal/components";
import {
  act,
  createEvent,
  fireEvent,
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import { patchItem } from "@/lib/library/api";
import { RenameModal } from "@/sections/library/LibraryNameModal";

jest.mock("@/lib/library/api", () => ({
  patchItem: jest.fn(),
  revalidateLibrary: jest.fn(),
}));

beforeEach(() => jest.mocked(patchItem).mockReset());

interface RenameButtonProps {
  name: string;
}

function RenameButton({ name }: RenameButtonProps) {
  const modal = useCreateModal();
  return (
    <>
      <button type="button" onClick={() => modal.toggle(true)}>
        open
      </button>
      <modal.Provider>
        <RenameModal item={{ kind: "file", id: "f1", name }} />
      </modal.Provider>
    </>
  );
}

async function openRename(name = "plan.md") {
  render(<RenameButton name={name} />);
  fireEvent.click(screen.getByRole("button", { name: "open" }));
  const dialog = await screen.findByRole("dialog");
  return {
    dialog,
    input: within(dialog).getByRole<HTMLInputElement>("textbox"),
  };
}

describe("RenameModal", () => {
  it("names the item in its title", async () => {
    const { dialog } = await openRename();
    expect(within(dialog).getByText("Rename plan.md")).toBeVisible();
  });

  it.each([
    ["plan.md", "plan"],
    ["README", "README"],
    [".env", ""],
  ])("selects the stem of %s, not its extension", async (name, stem) => {
    const { input } = await openRename(name);
    expect(
      input.value.slice(input.selectionStart ?? 0, input.selectionEnd ?? 0)
    ).toBe(stem);
    expect(input.selectionStart).toBe(0);
  });

  it("saves on Enter, but not on the Enter that ends a composition", async () => {
    const { input } = await openRename();
    fireEvent.change(input, { target: { value: "計画.md" } });
    const composing = createEvent.keyDown(input, {
      key: "Enter",
      isComposing: true,
    });
    fireEvent(input, composing);
    expect(patchItem).not.toHaveBeenCalled();

    fireEvent.keyDown(input, { key: "Enter" });
    await waitFor(() => expect(patchItem).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("leaves a dialog that opened after a slow save open", async () => {
    let finish: () => void = () => {};
    jest.mocked(patchItem).mockReturnValue(
      new Promise<never>((resolve) => {
        finish = () => resolve({} as never);
      })
    );
    const user = setupUser();
    const { dialog, input } = await openRename();
    fireEvent.change(input, { target: { value: "goals.md" } });
    fireEvent.keyDown(input, { key: "Enter" });
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await user.click(screen.getByRole("button", { name: "open" }));
    expect(await screen.findByRole("dialog")).toBeVisible();

    await act(async () => finish());
    expect(screen.getByRole("dialog")).toBeVisible();
  });
});
