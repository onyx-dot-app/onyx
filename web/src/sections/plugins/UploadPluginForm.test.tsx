import { render, screen, setupUser, waitFor } from "@tests/setup/test-utils";
import { mockFetch } from "@tests/setup/integrationTestUtils";
import type { PluginUploadPreview } from "@/lib/plugins/types";
import type { PreparedSkillBundle } from "@/lib/skills/bundleUpload";
import { UploadPluginForm } from "@/sections/plugins/UploadPluginForm";

const page = { trail: [] };

jest.mock("@/lib/permissions/hooks", () => ({
  usePermissionAuthority: () => ({
    isGlobalHolder: false,
    isScopedManager: false,
  }),
}));

// The zip reader needs streams that jsdom lacks; upload.test.ts covers it.
let mockKindReads = 0;
jest.mock("@/lib/plugins/upload", () => ({
  pluginUploadKind: async ({ file }: { file: File }) => {
    mockKindReads += 1;
    return file.name.startsWith("skill-") ? "skill" : "plugin";
  },
}));

let mockPendingPrepare: Promise<PreparedSkillBundle> | null = null;
jest.mock("@/lib/skills/bundleUpload", () => {
  const actual = jest.requireActual("@/lib/skills/bundleUpload");
  return {
    ...actual,
    prepareSkillBundleUpload: (...args: unknown[]) =>
      mockPendingPrepare ?? actual.prepareSkillBundleUpload(...args),
  };
});

afterEach(() => {
  mockPendingPrepare = null;
  mockKindReads = 0;
  jest.restoreAllMocks();
});

function zip(name: string): File {
  return new File(["zip"], name, { type: "application/zip" });
}

function preview(over: Partial<PluginUploadPreview> = {}): PluginUploadPreview {
  return {
    manifest: {
      name: "review-kit",
      version: "1.2.0",
      description: "Review pull requests.",
      author: null,
      homepage: null,
      repository: null,
      license: null,
      keywords: [],
      unused_parts: ["commands"],
    },
    hooks: [],
    skills: [
      {
        path: "skills/review",
        name: "review",
        description: "Review a diff.",
        warnings: [],
      },
    ],
    needs: [
      {
        kind: "mcp",
        name: "linear",
        url: "https://mcp.linear.app/mcp",
        transport: "http",
        url_problem: null,
        supported: true,
        state: "not_available",
        reason: "not_set_up",
        integration_id: null,
        catalog_key: null,
        can_set_up: false,
      },
    ],
    warnings: [],
    target: {
      kind: "new_version",
      plugin_id: "11111111-1111-4111-8111-111111111111",
      plugin_name: "review-kit",
      version_number: 3,
      name_taken: false,
    },
    will_enable: true,
    unchanged: false,
    ...over,
  };
}

function formValue(init: RequestInit | undefined, key: string) {
  return init?.body instanceof FormData ? init.body.get(key) : null;
}

function renderModal() {
  const onSaved = jest.fn();
  const onContinueSkill = jest.fn();
  render(
    <UploadPluginForm
      page={page}
      onClose={jest.fn()}
      onSaved={onSaved}
      onContinueSkill={onContinueSkill}
    />
  );
  return { onSaved, onContinueSkill };
}

async function choose(file: File) {
  const user = setupUser();
  const input = screen
    .getByTestId("skill-bundle-dropzone")
    .querySelector<HTMLInputElement>('input[type="file"]');
  if (!input) throw new Error("No file input");
  await user.upload(input, file);
  return user;
}

test("a plugin zip shows the preview and Save as a new plugin asks for a free name", async () => {
  const fetchMock = mockFetch({
    "/api/integrations": [],
    "POST /api/plugins/upload/inspect": (init?: RequestInit) =>
      formValue(init, "save_as_new") === "true"
        ? preview({
            target: {
              kind: "new_plugin",
              plugin_id: null,
              plugin_name: "review-kit",
              version_number: 1,
              name_taken: true,
            },
          })
        : preview(),
    "POST /api/plugins/upload": {
      target: {
        kind: "new_plugin",
        plugin_id: null,
        plugin_name: "review-kit-copy",
        version_number: 1,
        name_taken: false,
      },
      plugin: { id: "p1", name: "review-kit-copy", plugin: null },
      enabled: false,
      unchanged: false,
    },
  });
  renderModal();
  const user = await choose(zip("review-kit.zip"));

  expect(
    await screen.findByText("Updates review-kit to Onyx version 3")
  ).toBeInTheDocument();
  // Only an admin adds an integration, so a member reads Not available.
  expect(screen.getByText("Not available")).toBeInTheDocument();
  expect(screen.getByText("Commands")).toBeInTheDocument();

  await user.click(
    screen.getByRole("checkbox", { name: "Save as a New Plugin" })
  );
  expect(
    await screen.findByText(
      "review-kit is already in use. Pick a different name."
    )
  ).toBeInTheDocument();
  const saveAsNew = fetchMock.mock.calls
    .filter(([url]) => String(url) === "/api/plugins/upload/inspect")
    .map(([, init]) => formValue(init, "save_as_new"));
  expect(saveAsNew).toEqual(["false", "true"]);

  const save = screen.getByRole("button", { name: "Save" });
  expect(save).toBeDisabled();
  const name = screen.getByRole("textbox", { name: "Name" });
  await user.clear(name);
  await user.type(name, "review-kit-copy");
  expect(screen.getByText("New plugin: review-kit-copy")).toBeInTheDocument();
  expect(save).toBeEnabled();
  await user.click(save);

  await waitFor(() =>
    expect(
      fetchMock.mock.calls.some(
        ([url]) => String(url) === "/api/plugins/upload"
      )
    ).toBe(true)
  );
  const [, saveInit] = fetchMock.mock.calls.find(
    ([url]) => String(url) === "/api/plugins/upload"
  ) ?? [undefined, undefined];
  expect(formValue(saveInit, "name")).toBe("review-kit-copy");
});

test("a save refused for a taken name asks for another name", async () => {
  const fetchMock = mockFetch({
    "/api/integrations": [],
    "POST /api/plugins/upload/inspect": () =>
      preview({
        target: {
          kind: "new_plugin",
          plugin_id: null,
          plugin_name: "review-kit",
          version_number: 1,
          name_taken: false,
        },
      }),
    "POST /api/plugins/upload": () =>
      new Response(
        JSON.stringify({
          error_code: "CONFLICT",
          detail:
            "You already have a skill or plugin named 'review-kit'. Pick a different name.",
          taken_name: "review-kit",
        }),
        { status: 409 }
      ),
  });
  const { onSaved } = renderModal();
  const user = await choose(zip("review-kit.zip"));
  await screen.findByText("New plugin: review-kit");
  expect(
    screen.queryByRole("textbox", { name: "Name" })
  ).not.toBeInTheDocument();

  await user.click(screen.getByRole("button", { name: "Save" }));

  expect(
    await screen.findByText(
      "review-kit is already in use. Pick a different name."
    )
  ).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
  expect(onSaved).not.toHaveBeenCalled();
  expect(
    fetchMock.mock.calls.filter(
      ([url]) => String(url) === "/api/plugins/upload"
    )
  ).toHaveLength(1);
});

test("a bad zip shows the reason from the server", async () => {
  mockFetch({
    "POST /api/plugins/upload/inspect": new Response(
      JSON.stringify({
        error_code: "INVALID_INPUT",
        detail: "plugin.json needs a 'name'.",
      }),
      { status: 400 }
    ),
  });
  renderModal();
  await choose(zip("bad.zip"));
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "plugin.json needs a 'name'."
  );
  expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
});

test("a zip with a skill and no plugin.json continues as a skill", async () => {
  const fetchMock = mockFetch({
    "POST /api/plugins/skill-bundle/inspect": {
      name: "notes",
      description: "Take notes.",
      instructions_markdown: "Take notes.",
      files: [],
    },
  });
  const { onContinueSkill } = renderModal();
  const user = await choose(zip("skill-notes.zip"));
  expect(await screen.findByText("This upload is a skill")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Continue" }));
  await waitFor(() => expect(onContinueSkill).toHaveBeenCalledTimes(1));
  expect(onContinueSkill.mock.calls[0][0].contents.name).toBe("notes");
  expect(
    fetchMock.mock.calls.some(
      ([url]) => String(url) === "/api/plugins/upload/inspect"
    )
  ).toBe(false);
});

test("a file that finishes preparing after the page closes is not read", async () => {
  let finishPrepare: (bundle: PreparedSkillBundle) => void = () => undefined;
  mockPendingPrepare = new Promise((resolve) => {
    finishPrepare = resolve;
  });
  const props = {
    onClose: jest.fn(),
    onSaved: jest.fn(),
    onContinueSkill: jest.fn(),
    page,
  };
  const { unmount } = render(<UploadPluginForm {...props} />);
  await choose(zip("review-kit.zip"));
  unmount();

  const file = zip("review-kit.zip");
  finishPrepare({ file, displayName: file.name, source: "zip" });
  await mockPendingPrepare;

  expect(mockKindReads).toBe(0);
});

test("a plugin saved off says the save turns on no integrations", async () => {
  mockFetch({
    "/api/integrations": [],
    "POST /api/plugins/upload/inspect": () =>
      preview({
        target: {
          kind: "new_plugin",
          plugin_id: null,
          plugin_name: "review-kit",
          version_number: 1,
          name_taken: false,
        },
        will_enable: false,
      }),
  });
  renderModal();
  await choose(zip("review-kit.zip"));

  expect(
    await screen.findByText(
      "The plugin is off after the save, so the save turns on no integrations."
    )
  ).toBeInTheDocument();
});

test("a plugin with hooks lists each hook and why Onyx skips one", async () => {
  mockFetch({
    "/api/integrations": [],
    "POST /api/plugins/upload/inspect": () =>
      preview({
        hooks: [
          {
            event: "PreToolUse",
            matcher: "Bash",
            type: "command",
            command: "python3 ${CLAUDE_PLUGIN_ROOT}/hooks/check.py",
            arguments: null,
            timeout_seconds: null,
            block_on_failure: false,
            unsupported_reason: null,
            supported: true,
          },
          {
            event: "Notification",
            matcher: null,
            type: "command",
            command: "notify.sh",
            arguments: null,
            timeout_seconds: null,
            block_on_failure: false,
            unsupported_reason: "Onyx does not run Notification hooks yet.",
            supported: false,
          },
        ],
      }),
  });
  renderModal();
  await choose(zip("review-kit.zip"));

  expect(await screen.findByText("Hooks · 2")).toBeInTheDocument();
  expect(
    screen.getByText("python3 ${CLAUDE_PLUGIN_ROOT}/hooks/check.py")
  ).toBeInTheDocument();
  expect(screen.getByText("All tools")).toBeInTheDocument();
  expect(screen.getByText("Runs")).toBeInTheDocument();
  expect(screen.getByText("Skipped")).toBeInTheDocument();
  expect(
    screen.getByText("Onyx does not run Notification hooks yet.")
  ).toBeInTheDocument();
});

test("a zip with the files of the current version says it changes nothing", async () => {
  mockFetch({
    "/api/integrations": [],
    "POST /api/plugins/upload/inspect": preview({
      unchanged: true,
      target: {
        kind: "new_version",
        plugin_id: "11111111-1111-4111-8111-111111111111",
        plugin_name: "review-kit",
        version_number: 2,
        name_taken: false,
      },
    }),
  });
  renderModal();
  await choose(zip("review-kit.zip"));

  expect(
    await screen.findByText(
      "No changes. review-kit is already at Onyx version 2."
    )
  ).toBeInTheDocument();
  expect(screen.queryByText(/Updates review-kit/)).not.toBeInTheDocument();
});

test("a skill zip for a new version of a plugin says it needs a plugin zip", async () => {
  const fetchMock = mockFetch({});
  render(
    <UploadPluginForm
      page={page}
      pluginId="11111111-1111-4111-8111-111111111111"
      onClose={jest.fn()}
      onSaved={jest.fn()}
      onContinueSkill={jest.fn()}
    />
  );
  await choose(zip("skill-notes.zip"));

  expect(await screen.findByRole("alert")).toHaveTextContent(
    "This file is a skill and has no plugin.json. Upload a plugin .zip to add a new version."
  );
  expect(screen.queryByText("This upload is a skill")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
  expect(fetchMock).not.toHaveBeenCalled();
});

test.each([
  [undefined, "Upload Plugin"],
  ["11111111-1111-4111-8111-111111111111", "Upload New Version"],
])("the upload page of plugin %s is titled %s", (pluginId, title) => {
  render(
    <UploadPluginForm
      page={page}
      pluginId={pluginId}
      onClose={jest.fn()}
      onSaved={jest.fn()}
      onContinueSkill={jest.fn()}
    />
  );
  expect(screen.getByRole("heading", { level: 1, name: title })).toBeVisible();
});

test("once read, the upload page is titled by the plugin the zip updates", async () => {
  mockFetch({
    "/api/integrations": [],
    "POST /api/plugins/upload/inspect": (init?: RequestInit) =>
      formValue(init, "save_as_new") === "true"
        ? preview({
            target: {
              kind: "new_plugin",
              plugin_id: null,
              plugin_name: "review-kit",
              version_number: 1,
              name_taken: false,
            },
          })
        : preview(),
  });
  renderModal();
  expect(
    screen.getByRole("heading", { level: 1, name: "Upload Plugin" })
  ).toBeVisible();
  const user = await choose(zip("review-kit.zip"));

  expect(
    await screen.findByRole("heading", {
      level: 1,
      name: "Upload New Version",
    })
  ).toBeVisible();

  await user.click(
    screen.getByRole("checkbox", { name: "Save as a New Plugin" })
  );
  expect(
    await screen.findByRole("heading", { level: 1, name: "Upload Plugin" })
  ).toBeVisible();
});

test("Save as a New Plugin keeps the name that the user typed, when it is turned off and on", async () => {
  mockFetch({
    "/api/integrations": [],
    "POST /api/plugins/upload/inspect": (init?: RequestInit) =>
      formValue(init, "save_as_new") === "true"
        ? preview({
            target: {
              kind: "new_plugin",
              plugin_id: null,
              plugin_name: "review-kit",
              version_number: 1,
              name_taken: true,
            },
          })
        : preview(),
  });
  renderModal();
  const user = await choose(zip("review-kit.zip"));
  const toggle = async () => {
    await user.click(
      await screen.findByRole("checkbox", { name: "Save as a New Plugin" })
    );
    await waitFor(() =>
      expect(
        screen.getByRole("checkbox", { name: "Save as a New Plugin" })
      ).toBeEnabled()
    );
  };

  await toggle();
  const name = await screen.findByRole("textbox", { name: "Name" });
  await user.clear(name);
  await user.type(name, "review-kit-copy");
  await toggle();
  expect(
    await screen.findByText("Updates review-kit to Onyx version 3")
  ).toBeVisible();
  await toggle();

  expect(await screen.findByRole("textbox", { name: "Name" })).toHaveValue(
    "review-kit-copy"
  );
  expect(screen.getByText("New plugin: review-kit-copy")).toBeVisible();
});

test("the page says which parts of a plugin Onyx uses, commands and hooks included", () => {
  renderModal();

  expect(
    screen.getByText(/^Commands in commands\/<name>\.md, which load as skills/)
  ).toBeVisible();
  expect(screen.getByText(/^Hooks in hooks\/hooks\.json/)).toBeVisible();
  expect(
    screen.getByText(
      "Onyx does not use agents, LSP servers, output styles, executables, themes or monitors."
    )
  ).toBeVisible();
});

test("a bundle from the file editor is read at once, with no file picker and a way back", async () => {
  const fetchMock = mockFetch({
    "/api/integrations": [],
    "POST /api/plugins/upload/inspect": preview(),
  });
  const onBack = jest.fn();
  const bundle = {
    file: zip("review-kit.zip"),
    displayName: "review-kit.zip",
    source: "zip" as const,
  };
  render(
    <UploadPluginForm
      page={page}
      composed={{ bundle, title: "Edit Files", onBack }}
      onClose={jest.fn()}
      onSaved={jest.fn()}
      onContinueSkill={jest.fn()}
    />
  );

  expect(
    await screen.findByText("Updates review-kit to Onyx version 3")
  ).toBeVisible();
  expect(
    screen.getByRole("heading", { level: 1, name: /^Edit Files/ })
  ).toBeVisible();
  expect(screen.queryByTestId("skill-bundle-dropzone")).not.toBeInTheDocument();
  expect(
    fetchMock.mock.calls.filter(
      ([url]) => String(url) === "/api/plugins/upload/inspect"
    )
  ).toHaveLength(1);

  await setupUser().click(
    screen.getByRole("button", { name: "Back to files" })
  );
  expect(onBack).toHaveBeenCalledTimes(1);
});
