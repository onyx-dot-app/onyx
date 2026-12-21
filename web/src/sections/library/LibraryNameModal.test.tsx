import { useEffect } from "react";
import { useCreateModal } from "@opal/components";
import { render, screen, within } from "@tests/setup/test-utils";
import { RenameModal } from "@/sections/library/LibraryNameModal";

jest.mock("@/lib/library/api", () => ({
  patchItem: jest.fn(),
  revalidateLibrary: jest.fn(),
}));

function OpenRenameModal() {
  const modal = useCreateModal();
  const { toggle } = modal;
  useEffect(() => toggle(true), [toggle]);
  return (
    <modal.Provider>
      <RenameModal item={{ kind: "file", id: "f1", name: "plan.md" }} />
    </modal.Provider>
  );
}

describe("RenameModal", () => {
  it("names the item in its title", async () => {
    render(<OpenRenameModal />);
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("Rename plan.md")).toBeVisible();
  });
});
