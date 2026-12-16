import { useState } from "react";
import { render, screen, setupUser, waitFor } from "@tests/setup/test-utils";
import type { PreparedSkillFilesUpload } from "@/lib/skills/bundleUpload";
import SkillBundleEditor, {
  bundleFiles,
} from "@/sections/customize/SkillBundleEditor";

// jsdom's File has no arrayBuffer().
const lintPy = Object.assign(new File(["print()"], "lint.py"), {
  arrayBuffer: async () => new TextEncoder().encode("print()").buffer,
});
const nested: PreparedSkillFilesUpload = {
  file: lintPy,
  displayName: "scripts/tools/lint.py",
  entries: [{ path: "scripts/tools/lint.py", size: 7 }],
  containsSkillMd: false,
};

function Harness() {
  const [added, setAdded] = useState<PreparedSkillFilesUpload[]>([]);
  const [removed, setRemoved] = useState<ReadonlySet<string>>(new Set());
  return (
    <>
      <button onClick={() => setAdded([nested])}>Stage lint.py</button>
      <SkillBundleEditor
        files={bundleFiles([{ path: "notes.md", size: 4 }], added, removed)}
        editing
        text="Write the report."
        onTextChange={() => {}}
        preview="Write the report."
        mode="raw"
        onModeChange={() => {}}
        busy={false}
        onAdd={() => {}}
        onRemove={(path) => setRemoved(new Set([path]))}
        onPreparingChange={() => {}}
        addedFileNote="Save Version adds this file to the skill."
      />
    </>
  );
}

test("a file added with folders shows under them, and is removed from there", async () => {
  const user = setupUser();
  render(<Harness />);
  await user.click(screen.getByRole("button", { name: "Stage lint.py" }));

  const lint = screen.getByRole("treeitem", { name: "lint.py" });
  expect(lint).toHaveAttribute("aria-level", "3");
  expect(screen.getByRole("treeitem", { name: "tools" })).toHaveAttribute(
    "aria-level",
    "2"
  );
  expect(screen.getByRole("treeitem", { name: "scripts" })).toHaveAttribute(
    "aria-level",
    "1"
  );

  await user.click(lint);
  const viewer = screen.getByRole("region", { name: "scripts/tools/lint.py" });
  await waitFor(() => expect(viewer).toHaveTextContent("print()"));
  await user.click(
    screen.getByRole("button", { name: "Remove scripts/tools/lint.py" })
  );
  expect(
    screen.queryByRole("treeitem", { name: "tools" })
  ).not.toBeInTheDocument();
});
