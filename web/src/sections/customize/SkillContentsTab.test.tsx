import { useState } from "react";
import {
  deferred,
  render,
  screen,
  setupUser,
  waitFor,
} from "@tests/setup/test-utils";
import { toast } from "@opal/layouts";
import SkillContentsTab from "@/sections/customize/SkillContentsTab";
import { FetchError } from "@/lib/fetcher";
import type { SkillEditableDetail, SkillVersion } from "@/lib/skills/types";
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
}: {
  onSaved?: () => Promise<boolean>;
  canEdit?: boolean;
}) {
  const [editing, setEditing] = useState(false);
  return (
    <SkillContentsTab
      fileUrl={(path) => `/api/plugins/custom-1/file?path=${path}`}
      name={detail.name}
      description={detail.description}
      versionNumber={1}
      instructions={detail.instructions_markdown}
      files={detail.files}
      edit={
        canEdit
          ? {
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
    await user.click(screen.getByRole("button", { name: "notes.md" }));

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
    await user.click(screen.getByRole("button", { name: "notes.md" }));
    expect(await screen.findByText("Old notes")).toBeInTheDocument();

    text = "New notes";
    await user.click(screen.getByRole("button", { name: "SKILL.md" }));
    await user.click(screen.getByRole("button", { name: "notes.md" }));
    expect(await screen.findByText("New notes")).toBeInTheDocument();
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
    await user.click(screen.getByRole("button", { name: "notes.md" }));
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

const versions: SkillVersion[] = [
  {
    id: "v1",
    version_number: 2,
    created_at: "2026-12-01T00:00:00Z",
    created_by_email: null,
    is_current: true,
    review_status: "draft",
    manifest_version: null,
  },
  {
    id: "v0",
    version_number: 1,
    created_at: "2026-11-01T00:00:00Z",
    created_by_email: null,
    is_current: false,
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
        edit={{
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
        edit={{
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
