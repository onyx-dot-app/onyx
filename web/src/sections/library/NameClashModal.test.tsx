import { render, screen } from "@tests/setup/test-utils";
import type { LibraryVersionView } from "@/lib/library/types";
import NameClashModal from "@/sections/library/NameClashModal";

function newest(
  created_by: LibraryVersionView["created_by"]
): LibraryVersionView {
  return {
    version: 14,
    file_id: "stored-v14",
    size: 10,
    title: null,
    reason: null,
    created_at: "2026-11-02T12:00:00Z",
    created_by,
    made_by_onyx: false,
    on_behalf_of: null,
    restored_from_version: null,
  };
}

test("a stale clash names the author of the newest version", () => {
  render(
    <NameClashModal
      name="plan.md"
      changedVersion={14}
      changedBy={newest({ id: "u2", email: "ada@example.com", name: "Ada" })}
      showApplyToAll={false}
      onChoose={jest.fn()}
    />
  );
  expect(screen.getByRole("dialog")).toHaveTextContent("It is now v14 by Ada.");
});

test("a stale clash with no known author leaves the author out", () => {
  render(
    <NameClashModal
      name="plan.md"
      changedVersion={14}
      changedBy={newest(null)}
      showApplyToAll={false}
      onChoose={jest.fn()}
    />
  );
  const dialog = screen.getByRole("dialog");
  expect(dialog).toHaveTextContent("It is now v14.");
  expect(dialog).not.toHaveTextContent("Unknown");
});
