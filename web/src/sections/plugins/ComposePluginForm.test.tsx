import {
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import { SWR_KEYS } from "@/lib/swr-keys";
import ComposePluginForm, {
  unsavedPluginFiles,
} from "@/sections/plugins/ComposePluginForm";
import type { ComposedBundle } from "@/sections/plugins/UploadPluginForm";
import type { BundleEditorFile } from "@/lib/skills/bundleUpload";

let mockComposed: ComposedBundle | null = null;
jest.mock("@/sections/plugins/UploadPluginForm", () => ({
  __esModule: true,
  UploadPluginForm: ({ composed }: { composed: ComposedBundle }) => {
    mockComposed = composed;
    return (
      <button type="button" onClick={composed.onBack}>
        Back to files
      </button>
    );
  },
}));

// The zip code needs streams that jsdom lacks. bundleUpload.test.ts covers it.
let mockStored: BundleEditorFile[] = [];
let mockPacked: { name: string; files: readonly BundleEditorFile[] } | null =
  null;
jest.mock("@/lib/skills/bundleUpload", () => ({
  readBundleFiles: async (_zip: Blob, skip: (path: string) => boolean) =>
    mockStored.filter((file) => !skip(file.path)),
  packageBundleFiles: async (
    name: string,
    files: readonly BundleEditorFile[]
  ) => {
    mockPacked = { name, files };
    return { file: new File(["zip"], name), displayName: name, source: "zip" };
  },
}));

function renderForm(editing = false) {
  render(
    <ComposePluginForm
      editing={
        editing ? { pluginId: "kit", versionId: "version-2" } : undefined
      }
      onClose={jest.fn()}
      onContinueSkill={jest.fn()}
      onSaved={jest.fn()}
      page={{ trail: [] }}
    />
  );
}

afterEach(() => {
  unsavedPluginFiles.clear();
  mockComposed = null;
  mockStored = [];
  mockPacked = null;
  jest.restoreAllMocks();
});

test("an edit opens the files of the version, without the command skills that Onyx writes", async () => {
  mockStored = [
    { path: ".claude-plugin/plugin.json", text: '{"name": "kit"}' },
    { path: "commands/hello.md", text: "Say hello." },
    { path: "onyx-commands/command-hello/SKILL.md", text: "generated" },
  ];
  const fetchMock = jest
    .spyOn(global, "fetch")
    .mockResolvedValue(new Response("zip"));
  renderForm(true);

  expect(
    await screen.findByRole("heading", { level: 1, name: /^Edit Files/ })
  ).toBeVisible();
  expect(
    await screen.findByRole("button", { name: "commands/hello.md" })
  ).toBeVisible();
  expect(
    screen.queryByRole("button", { name: /onyx-commands/ })
  ).not.toBeInTheDocument();
  expect(screen.getByRole("textbox", { name: "Plugin Name" })).toBeDisabled();
  expect(fetchMock).toHaveBeenCalledWith(
    SWR_KEYS.pluginVersionBundle("kit", "version-2")
  );
});

test("an edit whose files do not load says so and cannot continue", async () => {
  jest
    .spyOn(global, "fetch")
    .mockResolvedValue(new Response(null, { status: 500 }));
  renderForm(true);

  expect(
    await screen.findByText("Could not load the files of this plugin.")
  ).toBeVisible();
  expect(screen.getByRole("button", { name: "Continue" })).toBeDisabled();
});

test("Continue packs the files for the preview, and Back to files keeps the edits", async () => {
  renderForm();
  const user = setupUser();
  await user.type(
    screen.getByRole("textbox", { name: "Description" }),
    "Ops helpers."
  );

  await user.click(screen.getByRole("button", { name: "Continue" }));
  await waitFor(() => expect(mockComposed).not.toBeNull());
  expect(mockComposed?.title).toBe("Create Plugin");
  expect(mockPacked?.name).toBe("my-plugin.zip");
  expect(mockPacked?.files.map((file) => file.path)).toEqual([
    ".claude-plugin/plugin.json",
    "skills/my-skill/SKILL.md",
  ]);

  await user.click(screen.getByRole("button", { name: "Back to files" }));
  expect(screen.getByRole("textbox", { name: "Description" })).toHaveValue(
    "Ops helpers."
  );
});

test("Cancel after a change asks before it discards the files", async () => {
  const onClose = jest.fn();
  render(
    <ComposePluginForm
      onClose={onClose}
      onContinueSkill={jest.fn()}
      onSaved={jest.fn()}
      page={{ trail: [] }}
    />
  );
  const user = setupUser();
  await user.type(
    screen.getByRole("textbox", { name: "Description" }),
    "Ops helpers."
  );

  await user.click(screen.getByRole("button", { name: "Cancel" }));
  const dialog = await screen.findByRole("dialog");
  expect(onClose).not.toHaveBeenCalled();
  const buttons = within(dialog).getAllByRole("button");
  // The last button discards. The others keep the user on the page.
  await user.click(buttons[buttons.length - 1] ?? dialog);

  expect(onClose).toHaveBeenCalledTimes(1);
});

test("an editor that closes with unsaved files, as on Back, opens on them again", async () => {
  const user = setupUser();
  const first = render(
    <ComposePluginForm
      onClose={jest.fn()}
      onContinueSkill={jest.fn()}
      onSaved={jest.fn()}
      page={{ trail: [] }}
    />
  );
  await user.type(
    screen.getByRole("textbox", { name: "Description" }),
    "Kept after Back."
  );
  // The browser's Back removes the editor with no question.
  first.unmount();

  const onClose = jest.fn();
  render(
    <ComposePluginForm
      onClose={onClose}
      onContinueSkill={jest.fn()}
      onSaved={jest.fn()}
      page={{ trail: [] }}
    />
  );
  expect(screen.getByRole("textbox", { name: "Description" })).toHaveValue(
    "Kept after Back."
  );

  // The files still count as unsaved, and a discard forgets them.
  await user.click(screen.getByRole("button", { name: "Cancel" }));
  expect(onClose).not.toHaveBeenCalled();
  await user.click(
    within(await screen.findByRole("dialog")).getByRole("button", {
      name: /Discard/,
    })
  );
  expect(onClose).toHaveBeenCalledTimes(1);
  expect(unsavedPluginFiles.size).toBe(0);
});

test("Cancel with no change leaves at once", async () => {
  const onClose = jest.fn();
  render(
    <ComposePluginForm
      onClose={onClose}
      onContinueSkill={jest.fn()}
      onSaved={jest.fn()}
      page={{ trail: [] }}
    />
  );

  await setupUser().click(screen.getByRole("button", { name: "Cancel" }));

  expect(onClose).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
});

test("files with no plugin.json do not continue", async () => {
  renderForm();
  const user = setupUser();
  await user.click(
    screen.getByRole("button", { name: "Remove .claude-plugin/plugin.json" })
  );

  await user.click(screen.getByRole("button", { name: "Continue" }));

  expect(screen.getByRole("alert")).toHaveTextContent(
    /^The plugin needs a plugin\.json file/
  );
  expect(mockComposed).toBeNull();
});
