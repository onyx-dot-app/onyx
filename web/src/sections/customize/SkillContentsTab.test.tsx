import type { SkillVersionResponse } from "@onyx-ai/shared/api";
import { useState } from "react";
import {
  deferred,
  render,
  screen,
  act,
  fireEvent,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import { toast } from "@opal/layouts";
import SkillContentsTab from "@/sections/customize/SkillContentsTab";
import { FetchError } from "@/lib/fetcher";
import type { SkillEditableDetail } from "@/lib/skills/types";
import messages from "@/i18n/messages/en.json";

const mockFetch = jest.fn();
jest.mock("@/lib/fetcher", () => ({
  ...jest.requireActual("@/lib/fetcher"),
  errorHandlingFetcher: (...args: unknown[]) => mockFetch(...args),
}));

const mockPatchUserSkill = jest.fn();
const mockRemoveUserSkillFile = jest.fn();
const mockRestorePluginVersion = jest.fn();
jest.mock("@/lib/skills/api", () => ({
  ...jest.requireActual("@/lib/skills/api"),
  restorePluginVersion: (...args: unknown[]) =>
    mockRestorePluginVersion(...args),
  patchPlugin: (...args: unknown[]) => mockPatchUserSkill(...args),
  removePluginFile: (...args: unknown[]) => mockRemoveUserSkillFile(...args),
}));

const detail = {
  id: "skill-id",
  name: "report-writer",
  description: "Writes reports",
  instructions_markdown: "Write the report.",
  current_version_id: "v1",
  files: [{ path: "notes.md", size: 4 }],
} as SkillEditableDetail;

function Harness({
  onSaved = async () => true,
  canEdit = true,
  files = detail.files,
  instructions = detail.instructions_markdown,
}: {
  onSaved?: () => Promise<boolean>;
  canEdit?: boolean;
  files?: SkillEditableDetail["files"];
  instructions?: string;
}) {
  const [editing, setEditing] = useState(false);
  return (
    <SkillContentsTab
      fileUrl={(path) => `/api/plugins/custom-1/file?path=${path}`}
      name={detail.name}
      description={detail.description}
      versionNumber={1}
      instructions={instructions}
      files={files}
      mode={
        canEdit
          ? {
              kind: "edit",
              detail,
              locked: false,
              editing,
              onEditingChange: setEditing,
              onDirtyChange: () => {},
              confirmLeave: (leave) => leave(),
              onSaved,
              versionsFailed: false,
              refreshVersions: async () => undefined,
              canPublish: false,
              shownVersionId: null,
              onVersionChange: () => {},
            }
          : undefined
      }
    />
  );
}

describe("SkillContentsTab file view", () => {
  beforeEach(() => {
    mockFetch.mockReset().mockImplementation(async (url: string) => {
      if (url === "/api/plugins/skill-id/versions/v1/file?path=notes.md")
        return { text: "# Notes\n\nRead the **notes**.", published_text: null };
      throw new Error(`Unexpected fetch ${url}`);
    });
  });

  it("shows a saved markdown file rendered, or as its source", async () => {
    const user = setupUser();
    render(<Harness />);
    await user.click(screen.getByRole("treeitem", { name: "notes.md" }));

    expect(await screen.findByText("Notes")).toBeInTheDocument();
    expect(screen.queryByText("# Notes")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Raw markdown" }));
    expect(await screen.findByText("# Notes")).toBeInTheDocument();
  });

  it("reads a file of the version a user who may not edit the skill runs, and reads it again when it opens again", async () => {
    let text = "Old notes";
    mockFetch.mockImplementation(async (url: string) => {
      if (url === "/api/plugins/custom-1/file?path=notes.md") return { text };
      throw new Error(`Unexpected fetch ${url}`);
    });
    const user = setupUser();
    render(<Harness canEdit={false} />);
    await user.click(screen.getByRole("treeitem", { name: "notes.md" }));
    expect(await screen.findByText("Old notes")).toBeInTheDocument();

    text = "New notes";
    await user.click(screen.getByRole("treeitem", { name: "SKILL.md" }));
    await user.click(screen.getByRole("treeitem", { name: "notes.md" }));
    expect(await screen.findByText("New notes")).toBeInTheDocument();
  });
});

const file = (path: string) => ({ path, size: 4 });
// More files than a tree opens in full.
const manyFiles = [
  ...["api", "auth", "billing", "charts", "errors", "guide"].map((name) =>
    file(`references/${name}.md`)
  ),
  ...["build", "check", "lint", "release", "test"].map((name) =>
    file(`scripts/${name}.py`)
  ),
  file("references/deep/endpoints.md"),
];

describe("SkillContentsTab file tree", () => {
  beforeEach(() => {
    mockFetch.mockReset().mockResolvedValue({
      text: "File text",
      published_text: null,
    });
  });

  it("lists SKILL.md first, then folders, then files, each by name, with each file under its folder", () => {
    render(
      <Harness
        files={[
          file("zeta.md"),
          file("references/guide.md"),
          file("alpha.md"),
          file("scripts/lint.py"),
        ]}
      />
    );
    const tree = screen.getByRole("tree", { name: "Skill files" });
    const topLevel = within(tree)
      .getAllByRole("treeitem")
      .filter((item) => item.getAttribute("aria-level") === "1")
      .map((item) => item.textContent);
    expect(topLevel).toEqual([
      "SKILL.md",
      "references",
      "scripts",
      "alpha.md",
      "zeta.md",
    ]);
    // A skill with few files shows every folder open.
    expect(screen.getByRole("treeitem", { name: "guide.md" })).toHaveAttribute(
      "aria-level",
      "2"
    );
  });

  it("opens and closes a folder, and in a larger skill starts folders off the selected path closed", async () => {
    const user = setupUser();
    render(<Harness files={manyFiles} />);
    const folder = screen.getByRole("treeitem", { name: "scripts" });
    expect(folder).toHaveAttribute("aria-expanded", "false");
    expect(
      screen.queryByRole("treeitem", { name: "lint.py" })
    ).not.toBeInTheDocument();

    await user.click(folder);
    expect(folder).toHaveAttribute("aria-expanded", "true");
    await user.click(screen.getByRole("treeitem", { name: "lint.py" }));
    expect(screen.getByRole("treeitem", { name: "lint.py" })).toHaveAttribute(
      "aria-selected",
      "true"
    );
    expect(await screen.findByText("File text")).toBeInTheDocument();

    await user.click(folder);
    expect(
      screen.queryByRole("treeitem", { name: "lint.py" })
    ).not.toBeInTheDocument();
  });

  it("opens the folders of a file that a link selects", async () => {
    const user = setupUser();
    render(
      <Harness
        files={manyFiles}
        instructions="Read [the endpoints](references/deep/endpoints.md)."
      />
    );
    expect(
      screen.queryByRole("treeitem", { name: "endpoints.md" })
    ).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "the endpoints" }));
    expect(
      screen.getByRole("treeitem", { name: "references" })
    ).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("treeitem", { name: "deep" })).toHaveAttribute(
      "aria-expanded",
      "true"
    );
    expect(
      screen.getByRole("treeitem", { name: "endpoints.md" })
    ).toHaveAttribute("aria-selected", "true");
    expect(await screen.findByText("File text")).toBeInTheDocument();
  });

  it("moves through the tree with the arrow keys, Home, End and Enter", async () => {
    const user = setupUser();
    render(<Harness files={manyFiles} />);
    const item = (name: string) => screen.getByRole("treeitem", { name });
    // The selected file is the one tab stop of the tree.
    expect(item("SKILL.md")).toHaveAttribute("tabindex", "0");
    expect(item("references")).toHaveAttribute("tabindex", "-1");

    act(() => item("SKILL.md").focus());
    await user.keyboard("{ArrowDown}");
    expect(item("references")).toHaveFocus();
    await user.keyboard("{ArrowRight}");
    expect(item("references")).toHaveAttribute("aria-expanded", "true");
    expect(item("references")).toHaveFocus();
    await user.keyboard("{ArrowRight}");
    expect(item("deep")).toHaveFocus();
    await user.keyboard("{ArrowDown}{Enter}");
    expect(item("api.md")).toHaveAttribute("aria-selected", "true");
    expect(await screen.findByText("File text")).toBeInTheDocument();
    await user.keyboard("{ArrowLeft}");
    expect(item("references")).toHaveFocus();
    await user.keyboard("{ArrowLeft}");
    expect(item("references")).toHaveAttribute("aria-expanded", "false");
    await user.keyboard("{End}");
    expect(item("scripts")).toHaveFocus();
    await user.keyboard("{Home}");
    expect(item("SKILL.md")).toHaveFocus();
  });

  it("shows a file in one scrolling viewer in both modes, with no file name above it", async () => {
    mockFetch.mockResolvedValue({
      text: "# Notes\n\nRead the **notes**.",
      published_text: null,
    });
    const user = setupUser();
    render(<Harness />);
    await user.click(screen.getByRole("treeitem", { name: "notes.md" }));
    expect(screen.queryByText("/notes.md")).not.toBeInTheDocument();

    const viewer = screen.getByRole("region", { name: "notes.md" });
    expect(viewer).toHaveClass("overflow-y-auto");
    expect(await within(viewer).findByText("Notes")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Raw markdown" }));
    expect(screen.getByRole("region", { name: "notes.md" })).toBe(viewer);
    expect(await within(viewer).findByText("# Notes")).toBeInTheDocument();
  });

  it("puts the Rendered and Markdown toggle in the open file's header, with Edit in the toolbar above the card", async () => {
    const user = setupUser();
    render(<Harness />);
    const toggle = screen.getByRole("button", { name: "Raw markdown" });
    const viewer = screen.getByRole("region", { name: "SKILL.md" });
    expect(viewer).toContainElement(toggle);
    const card = screen
      .getByRole("tree", { name: "Skill files" })
      .closest(".opal-card");
    expect(card).not.toContainElement(
      screen.getByRole("button", { name: "Edit" })
    );

    await user.click(toggle);
    expect(within(viewer).getByText(/Write the report\./)).toBeInTheDocument();
    expect(viewer).toContainElement(
      screen.getByRole("button", { name: "Rendered markdown" })
    );
  });

  it("puts a reader's toggle in the file header, and hides it for a file with no rendered view", async () => {
    const user = setupUser();
    render(
      <Harness canEdit={false} files={[file("notes.md"), file("lint.py")]} />
    );
    expect(screen.getByRole("region", { name: "SKILL.md" })).toContainElement(
      screen.getByRole("button", { name: "Raw markdown" })
    );

    await user.click(screen.getByRole("treeitem", { name: "lint.py" }));
    expect(
      screen.queryByRole("button", { name: "Raw markdown" })
    ).not.toBeInTheDocument();
    await user.click(screen.getByRole("treeitem", { name: "notes.md" }));
    expect(
      screen.getByRole("button", { name: "Raw markdown" })
    ).toBeInTheDocument();
    expect(await screen.findByText("File text")).toBeInTheDocument();
  });

  it("opens another file at the top of the viewer", async () => {
    const user = setupUser();
    render(<Harness />);
    const viewer = screen.getByRole("region", { name: "SKILL.md" });
    Object.defineProperty(viewer, "scrollTop", { value: 200, writable: true });
    await user.click(screen.getByRole("treeitem", { name: "notes.md" }));
    expect(screen.getByRole("region", { name: "notes.md" }).scrollTop).toBe(0);
    expect(await screen.findByText("File text")).toBeInTheDocument();
  });

  it("edits SKILL.md in the same scrolling viewer as its rendered text", async () => {
    const user = setupUser();
    render(<Harness />);
    const viewer = screen.getByRole("region", { name: "SKILL.md" });
    expect(within(viewer).getByText("Write the report.")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Edit" }));
    expect(screen.getByRole("region", { name: "SKILL.md" })).toBe(viewer);
    expect(
      within(viewer).getByRole("textbox", { name: "SKILL.md" })
    ).toBeInTheDocument();
  });

  it("scrolls the file tree in its own pane", () => {
    render(<Harness files={manyFiles} />);
    const pane = screen
      .getByRole("tree", { name: "Skill files" })
      .closest(".overflow-y-auto");
    expect(pane).not.toBeNull();
    expect(pane).not.toContainElement(
      screen.getByRole("region", { name: "SKILL.md" })
    );
  });
});

describe("SkillContentsTab divider", () => {
  class TestPointerEvent extends MouseEvent {
    pointerId: number;
    constructor(type: string, init: PointerEventInit = {}) {
      super(type, init);
      this.pointerId = init.pointerId ?? 0;
    }
  }
  const pointerEvent = Object.getOwnPropertyDescriptor(window, "PointerEvent");

  beforeEach(() => {
    mockFetch.mockReset();
    jest
      .spyOn(HTMLElement.prototype, "getBoundingClientRect")
      .mockReturnValue(DOMRect.fromRect({ x: 0, y: 0, width: 1000 }));
    Object.defineProperty(window, "PointerEvent", {
      configurable: true,
      value: TestPointerEvent,
    });
  });

  afterEach(() => {
    if (pointerEvent)
      Object.defineProperty(window, "PointerEvent", pointerEvent);
    else Reflect.deleteProperty(window, "PointerEvent");
    jest.restoreAllMocks();
  });

  it("resizes the file tree by drag and from the keyboard", async () => {
    const user = setupUser();
    render(<Harness />);
    const divider = screen.getByRole("separator", {
      name: "Resize the file tree",
    });
    Object.assign(divider, { setPointerCapture: () => undefined });
    const width = () => Number(divider.getAttribute("aria-valuenow"));
    const start = width();

    act(() => divider.focus());
    await user.keyboard("{ArrowRight}");
    expect(width()).toBe(start + 16);
    await user.keyboard("{ArrowLeft}{ArrowLeft}");
    expect(width()).toBe(start - 16);

    fireEvent.pointerDown(divider, { button: 0, pointerId: 1, clientX: 200 });
    fireEvent.pointerMove(divider, { pointerId: 1, clientX: 280 });
    fireEvent.pointerUp(divider, { pointerId: 1, clientX: 280 });
    expect(width()).toBe(start + 64);
  });

  it("resizes from the keyboard after a click on the divider", async () => {
    const user = setupUser();
    render(<Harness />);
    const divider = screen.getByRole("separator", {
      name: "Resize the file tree",
    });
    Object.assign(divider, { setPointerCapture: () => undefined });
    const width = () => Number(divider.getAttribute("aria-valuenow"));
    const start = width();

    fireEvent.pointerDown(divider, { button: 0, pointerId: 1, clientX: 200 });
    fireEvent.pointerUp(divider, { pointerId: 1, clientX: 200 });
    expect(divider).toHaveFocus();
    await user.keyboard("{ArrowRight}");
    expect(width()).toBe(start + 16);
  });

  // jsdom has no native drag, so the test checks what stops it: the drag's
  // pointerdown cancels its default and drops the double-click's selection.
  it("drags again after a double-click resets the divider", async () => {
    const user = setupUser();
    render(<Harness />);
    const divider = screen.getByRole("separator", {
      name: "Resize the file tree",
    });
    Object.assign(divider, { setPointerCapture: () => undefined });
    const width = () => Number(divider.getAttribute("aria-valuenow"));
    const start = width();

    act(() => divider.focus());
    await user.keyboard("{ArrowRight}");
    await user.dblClick(divider);
    expect(width()).toBe(start);
    const selection = window.getSelection();
    selection?.selectAllChildren(
      screen.getByRole("treeitem", { name: "notes.md" })
    );

    expect(
      fireEvent.pointerDown(divider, { button: 0, pointerId: 1, clientX: 200 })
    ).toBe(false);
    expect(selection?.isCollapsed).toBe(true);
    fireEvent.pointerMove(divider, { pointerId: 1, clientX: 280 });
    fireEvent.pointerUp(divider, { pointerId: 1, clientX: 280 });
    expect(width()).toBe(start + 80);
  });
});

describe("SkillContentsTab partial save", () => {
  beforeEach(() => {
    mockFetch.mockReset().mockResolvedValue({
      text: "notes",
      published_text: null,
    });
    mockPatchUserSkill.mockReset();
    mockRemoveUserSkillFile.mockReset();
  });

  it("reloads the saved version after a later step fails, and retries only the rest from it", async () => {
    const user = setupUser();
    const onSaved = jest.fn().mockResolvedValue(true);
    mockPatchUserSkill.mockResolvedValue({ current_version_id: "v2" });
    mockRemoveUserSkillFile
      .mockRejectedValueOnce(new Error("Remove failed"))
      .mockResolvedValueOnce({ current_version_id: "v3" });

    render(<Harness onSaved={onSaved} />);
    await user.click(screen.getByRole("button", { name: "Edit" }));
    const editor = screen.getByRole("textbox", { name: "SKILL.md" });
    await user.clear(editor);
    await user.click(editor);
    await user.paste(
      '---\nname: "report-writer"\ndescription: "Writes better reports"\n---\n\nWrite the report.'
    );
    await user.click(screen.getByRole("treeitem", { name: "notes.md" }));
    await user.click(screen.getByRole("button", { name: "Remove notes.md" }));
    await user.click(screen.getByRole("button", { name: "Save Version" }));

    await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(1));
    expect(mockRemoveUserSkillFile).toHaveBeenCalledWith(
      "skill-id",
      "notes.md",
      "v2"
    );

    await user.click(screen.getByRole("button", { name: "Save Version" }));
    await waitFor(() =>
      expect(mockRemoveUserSkillFile).toHaveBeenCalledTimes(2)
    );
    expect(mockPatchUserSkill).toHaveBeenCalledTimes(1);
    expect(mockRemoveUserSkillFile).toHaveBeenLastCalledWith(
      "skill-id",
      "notes.md",
      "v2"
    );
  });
});

const versions: SkillVersionResponse[] = [
  {
    id: "v1",
    version_number: 2,
    created_at: "2026-12-01T00:00:00Z",
    created_by_email: null,
    is_current: true,
    user_runs: true,
    review_status: "draft",
    manifest_version: null,
  },
  {
    id: "v0",
    version_number: 1,
    created_at: "2026-11-01T00:00:00Z",
    created_by_email: null,
    is_current: false,
    user_runs: false,
    review_status: "draft",
    manifest_version: null,
  },
];

function VersionsHarness() {
  const [editing, setEditing] = useState(false);
  const [shown, setShown] = useState<string | null>(null);
  return (
    <>
      <button onClick={() => setShown("v0")}>View version 1</button>
      <SkillContentsTab
        fileUrl={(path) => `/api/plugins/custom-1/file?path=${path}`}
        name={detail.name}
        description={detail.description}
        versionNumber={2}
        instructions={detail.instructions_markdown}
        files={detail.files}
        mode={{
          kind: "edit",
          detail,
          locked: false,
          editing,
          onEditingChange: setEditing,
          onDirtyChange: () => {},
          confirmLeave: (leave) => leave(),
          onSaved: async () => true,
          versions,
          versionsFailed: false,
          refreshVersions: async () => versions,
          canPublish: false,
          shownVersionId: shown,
          onVersionChange: setShown,
        }}
      />
    </>
  );
}

test("a save refused for a newer version shows one stale notice, which also stops a restore", async () => {
  const user = setupUser();
  mockPatchUserSkill.mockRejectedValue(
    new FetchError("Stale", 409, {
      detail: "Stale",
      error_code: "PLUGIN_VERSION_STALE",
    })
  );
  render(<VersionsHarness />);
  await user.click(screen.getByRole("button", { name: "Edit" }));
  const editor = screen.getByRole("textbox", { name: "SKILL.md" });
  await user.click(editor);
  await user.keyboard("{Control>}{End}{/Control} More.");
  await user.click(screen.getByRole("button", { name: "Save Version" }));

  const title = messages.skills.editor.staleVersion.title;
  expect(await screen.findByText(title)).toBeVisible();
  await user.click(screen.getByRole("button", { name: "Cancel" }));
  await user.click(screen.getByRole("button", { name: "View version 1" }));

  expect(screen.getAllByText(title)).toHaveLength(1);
  expect(
    screen.getByRole("button", {
      name: messages.skills.modals.versions.restore.ariaLabel.replace(
        "{number}",
        "1"
      ),
    })
  ).toBeDisabled();
});

test.each([
  { after: "left Contents", expected: 0 },
  { after: "moved to the current version", expected: 0 },
  { after: "stayed", expected: 1 },
] as const)(
  "a restore that ends after the user $after navigates $expected times",
  async ({ after, expected }) => {
    const user = setupUser();
    const restore = deferred<{ current_version_id: string }>();
    mockRestorePluginVersion.mockReturnValue(restore.promise);
    const onVersionChange = jest.fn();
    const tab = (shownVersionId: string | null) => (
      <SkillContentsTab
        fileUrl={(path) => `/api/plugins/custom-1/file?path=${path}`}
        name={detail.name}
        description={detail.description}
        versionNumber={1}
        instructions={detail.instructions_markdown}
        files={detail.files}
        mode={{
          kind: "edit",
          detail,
          locked: false,
          editing: false,
          onEditingChange: () => {},
          onDirtyChange: () => {},
          confirmLeave: (leave) => leave(),
          onSaved: async () => true,
          versions,
          versionsFailed: false,
          refreshVersions: async () => versions,
          canPublish: false,
          shownVersionId,
          onVersionChange,
        }}
      />
    );
    const { rerender, unmount } = render(tab("v0"));
    const success = jest.spyOn(toast, "success");
    await user.click(
      screen.getByRole("button", {
        name: messages.skills.modals.versions.restore.ariaLabel.replace(
          "{number}",
          "1"
        ),
      })
    );
    if (after === "left Contents") unmount();
    if (after === "moved to the current version") rerender(tab(null));

    restore.resolve({ current_version_id: "v2" });
    // waitFor settles the pending promises before it returns.
    await waitFor(() => expect(success).toHaveBeenCalled());
    expect(onVersionChange).toHaveBeenCalledTimes(expected);
  }
);
