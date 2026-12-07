import {
  deferred,
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import { toast } from "@opal/layouts";
import { mockFetch, requestBody } from "@tests/setup/integrationTestUtils";
import CustomizeSkillPage from "@/sections/customize/CustomizeSkillPage";
import messages from "@/i18n/messages/en.json";
import {
  builtinFixture,
  customFixture,
} from "@/lib/skills/__fixtures__/picker";
import type { CustomSkill, SkillEditableDetail } from "@/lib/skills/types";

const copy = messages.customize.skillPage;

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  usePathname: () => window.location.pathname,
  useSearchParams: () => new URLSearchParams(window.location.search),
}));
jest.mock("@/lib/permissions/hooks", () => ({
  usePermissionAuthority: () => ({
    isGlobalHolder: false,
    isScopedManager: false,
  }),
}));
// Stages a two-file upload without reading real files.
jest.mock("@/sections/skills/SkillFilesPicker", () => ({
  __esModule: true,
  default: ({
    onChange,
  }: {
    onChange: (upload: {
      file: File;
      displayName: string;
      entries: { path: string; size: number }[];
      containsSkillMd: boolean;
    }) => void;
  }) => (
    <button
      type="button"
      onClick={() =>
        onChange({
          file: new File(["zip"], "pair.zip"),
          displayName: "pair.zip",
          entries: [
            { path: "a.md", size: 1 },
            { path: "b.md", size: 1 },
          ],
          containsSkillMd: false,
        })
      }
    >
      Stage pair
    </button>
  ),
}));
jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({ user: { id: "user-me", email: "me@example.com" } }),
}));

function detail(over: Partial<CustomSkill>): SkillEditableDetail {
  return {
    ...customFixture({
      id: "custom-1",
      name: "report-writer",
      current_version_id: "version-2",
      ...over,
    }),
    instructions_markdown: "# Report writer\n\nWrite the report.",
    files: [{ path: "references/guide.md", size: 40 }],
  };
}

function open(
  skill: SkillEditableDetail,
  url = "/app/customize/skills/custom-1",
  from?: "admin"
) {
  window.history.replaceState(null, "", url);
  const fetchMock = mockFetch({
    "/api/plugins/custom-1/edit": skill,
    "/api/plugins/custom-1/preview": {
      source: "custom",
      id: "custom-1",
      name: skill.name,
      description: skill.description,
      author_email: null,
      instructions_markdown: skill.instructions_markdown,
      files: skill.files,
    },
    "/api/plugins": { builtins: [], customs: [skill] },
    "/api/plugins/custom-1/versions": [
      {
        id: "version-2",
        version_number: 2,
        created_at: "2026-11-01T10:00:00Z",
        created_by_email: "me@example.com",
        is_current: true,
        review_status: "draft",
      },
      {
        id: "version-1",
        version_number: 1,
        created_at: "2026-10-01T10:00:00Z",
        created_by_email: "me@example.com",
        is_current: false,
        review_status: "draft",
      },
    ],
    "/api/plugins/custom-1/versions/version-1": {
      description: "The first description",
      instructions_markdown: "# Report writer\n\nThe first instructions.",
      files: [],
      plugin: null,
    },
    "PUT /api/plugins/custom-1/enabled": { ...skill, enabled: true },
    "POST /api/plugins/custom-1/versions/version-1/restore": {
      ...skill,
      current_version_id: "version-3",
      current_version_number: 3,
    },
  });
  render(<CustomizeSkillPage skillId="custom-1" from={from} />);
  return fetchMock;
}

afterEach(() => jest.restoreAllMocks());

test("an owner sees Overview, Contents and Versions", async () => {
  open(
    detail({
      user_permission: "OWNER",
      owner: { id: "user-me", email: "me@example.com" },
    })
  );
  const user = setupUser();
  expect(
    await screen.findByRole("tab", { name: copy.tabs.overview })
  ).toHaveAttribute("aria-selected", "true");
  expect(screen.getByRole("tab", { name: "Contents · 2" })).toBeVisible();
  await user.click(screen.getByRole("tab", { name: copy.tabs.versions }));
  expect(await screen.findByText("v2")).toBeVisible();
});

test("a version row opens that version, read-only, in Contents", async () => {
  open(
    detail({
      user_permission: "OWNER",
      owner: { id: "user-me", email: "me@example.com" },
    }),
    "/app/customize/skills/custom-1?tab=versions"
  );
  const user = setupUser();
  await user.click(await screen.findByText("v1"));

  expect(await screen.findByText("The first instructions.")).toBeVisible();
  expect(window.location.search).toBe("?tab=contents&version=version-1");
  expect(screen.getByRole("tab", { name: "Contents · 1" })).toBeVisible();
  expect(
    screen.queryByRole("button", { name: copy.contents.edit })
  ).not.toBeInTheDocument();

  expect(
    screen.getByRole("button", { name: copy.contents.download })
  ).toBeVisible();

  // The picker goes back to the current version, which can be edited.
  await user.click(screen.getByRole("button", { name: "Version" }));
  expect(screen.getByRole("option", { name: /^v1/ })).toHaveAttribute(
    "aria-selected",
    "true"
  );
  await user.click(screen.getByRole("option", { name: /^v2 · current/ }));
  expect(await screen.findByText("Write the report.")).toBeVisible();
  expect(window.location.search).toBe("?tab=contents");
  expect(
    screen.getByRole("button", { name: copy.contents.edit })
  ).toBeVisible();
});

test("Overview shows the audience and the group access", async () => {
  open(
    detail({
      user_permission: "OWNER",
      owner: { id: "user-me", email: "me@example.com" },
      public_permission: "VIEWER",
      installation_policy: "REQUIRED",
      group_summaries: [
        {
          group_id: 3,
          group_name: "Sales",
          permission: "VIEWER",
          installation_policy: "AVAILABLE",
        },
      ],
    })
  );

  expect(await screen.findByText("Audience")).toBeVisible();
  expect(screen.getByText("Required")).toBeVisible();
  expect(screen.getByText("Groups")).toBeVisible();
  expect(screen.getByText("Sales: Available")).toBeVisible();
  // The description is on Overview; SKILL.md is on Contents.
  expect(screen.getByText(copy.overview.description)).toBeVisible();
  expect(
    screen.getByText("Draft a structured report from notes.")
  ).toBeVisible();
  expect(screen.queryByText("Write the report.")).not.toBeInTheDocument();
});

test("a built-in skill opens read-only, with its SKILL.md on Contents", async () => {
  window.history.replaceState(null, "", "/app/customize/skills/pptx");
  mockFetch({
    "/api/plugins": {
      builtins: [builtinFixture({ id: "pptx", name: "pptx" })],
      customs: [],
    },
    "/api/plugins/pptx/preview": {
      source: "builtin",
      id: "pptx",
      name: "pptx",
      description: "Build PowerPoint decks.",
      author_email: null,
      instructions_markdown: "# pptx\n\nMake the deck.",
      files: [],
    },
  });
  render(<CustomizeSkillPage skillId="pptx" />);
  const user = setupUser();

  expect(await screen.findByText("Build PowerPoint decks.")).toBeVisible();
  expect(screen.getByText("Audience")).toBeVisible();
  expect(screen.getByText("Available")).toBeVisible();
  expect(
    screen.queryByRole("tab", { name: copy.tabs.versions })
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: copy.share })
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: copy.menu })
  ).not.toBeInTheDocument();

  await user.click(screen.getByRole("tab", { name: /^Contents/ }));
  expect(await screen.findByText("Make the deck.")).toBeVisible();
  expect(
    screen.queryByRole("button", { name: copy.contents.edit })
  ).not.toBeInTheDocument();
});

test("a viewer has no Versions tab and no Share", async () => {
  open(
    detail({
      user_permission: "VIEWER",
      owner: { id: "other", email: "other@example.com" },
    })
  );
  expect(
    await screen.findByRole("tab", { name: copy.tabs.overview })
  ).toBeVisible();
  expect(
    screen.queryByRole("tab", { name: copy.tabs.versions })
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: copy.share })
  ).not.toBeInTheDocument();
});

test("a viewer sees the supporting files on the Contents tab", async () => {
  open(
    detail({
      user_permission: "VIEWER",
      owner: { id: "other", email: "other@example.com" },
    }),
    "/app/customize/skills/custom-1?tab=contents"
  );
  expect(
    await screen.findByRole("button", { name: "references/guide.md" })
  ).toBeVisible();
});

test("a viewer who opens a Versions link sees Overview", async () => {
  open(
    detail({
      user_permission: "VIEWER",
      owner: { id: "other", email: "other@example.com" },
    }),
    "/app/customize/skills/custom-1?tab=versions"
  );
  expect(
    await screen.findByRole("tab", { name: copy.tabs.overview })
  ).toHaveAttribute("aria-selected", "true");
});

test("an owner edits SKILL.md and removes a file, then saves one edit", async () => {
  const fetchMock = mockFetch({
    "/api/plugins/custom-1/edit": {
      ...detail({ user_permission: "OWNER", current_version_id: "version-2" }),
    },
    "/api/plugins": {
      builtins: [],
      customs: [detail({ user_permission: "OWNER" })],
    },
    "/api/plugins/chat-skills": [],
    "/api/plugins/users-over-limit": { users: [] },
    "PATCH /api/plugins/custom-1": {
      ...detail({ user_permission: "OWNER" }),
      current_version_id: "version-3",
    },
    "DELETE /api/plugins/custom-1/files?path=references%2Fguide.md&base_version_id=version-3":
      {
        ...detail({ user_permission: "OWNER" }),
        current_version_id: "version-4",
      },
  });
  window.history.replaceState(
    null,
    "",
    "/app/customize/skills/custom-1?edit=1"
  );
  render(<CustomizeSkillPage skillId="custom-1" />);
  const user = setupUser();

  const editor = await screen.findByRole("textbox", {
    name: copy.contents.editorLabel,
  });
  expect(editor).toHaveValue(
    '---\nname: "report-writer"\ndescription: "Draft a structured report from notes."\n---\n\n# Report writer\n\nWrite the report.'
  );
  await user.clear(editor);
  await user.type(
    editor,
    '---\nname: "report-writer"\ndescription: "Writes the weekly report."\n---\n\nWrite it.'
  );
  await user.click(screen.getByRole("button", { name: "references/guide.md" }));
  await user.click(
    screen.getByRole("button", {
      name: "Remove references/guide.md",
    })
  );
  expect(
    screen.queryByRole("button", { name: "references/guide.md" })
  ).not.toBeInTheDocument();
  await user.click(
    screen.getByRole("button", { name: copy.contents.saveVersion })
  );

  await waitFor(() => expect(window.location.search).toBe("?tab=contents"));
  expect(requestBody(fetchMock, "PATCH", "/api/plugins/custom-1")).toEqual({
    description: "Writes the weekly report.",
    instructions_markdown: "Write it.",
    base_version_id: "version-2",
  });
});

test("a dot on the Versions tab shows a publish request waits for review", async () => {
  const owner = detail({ user_permission: "OWNER", pending_version_number: 2 });
  mockFetch({
    "/api/plugins/custom-1/edit": owner,
    "/api/plugins": { builtins: [], customs: [owner] },
    "/api/plugins/chat-skills": [],
    "/api/plugins/users-over-limit": { users: [] },
    "/api/plugins/custom-1/versions": [],
  });
  window.history.replaceState(null, "", "/app/customize/skills/custom-1");
  render(<CustomizeSkillPage skillId="custom-1" />);

  const versionsTab = await screen.findByRole("tab", { name: /Versions/ });
  expect(
    within(versionsTab).getByRole("img", {
      name: messages.skills.modals.share.pendingReview.title,
    })
  ).toBeInTheDocument();
});

test("a version the skill does not have shows an error, not the current contents", async () => {
  ownerRoutes({
    "/api/plugins/custom-1/versions": [
      {
        id: "version-2",
        version_number: 2,
        created_at: "2026-11-01T10:00:00Z",
        created_by_email: "me@example.com",
        is_current: true,
        review_status: "draft",
      },
    ],
  });
  window.history.replaceState(
    null,
    "",
    "/app/customize/skills/custom-1?tab=contents&version=gone"
  );
  render(<CustomizeSkillPage skillId="custom-1" />);

  expect(
    await screen.findByText(
      messages.skills.modals.versions.preview.loadError.title
    )
  ).toBeVisible();
  expect(
    screen.queryByRole("button", { name: copy.contents.edit })
  ).not.toBeInTheDocument();
});

test("a stale list cannot show the current contents under another version", async () => {
  // The cached list still marks version 1 current; the detail says 2.
  ownerRoutes({
    "/api/plugins/custom-1/versions": [
      {
        id: "version-1",
        version_number: 1,
        created_at: "2026-10-01T10:00:00Z",
        created_by_email: "me@example.com",
        is_current: true,
        review_status: "draft",
      },
    ],
    "/api/plugins/custom-1/versions/version-1": {
      description: "The first description",
      instructions_markdown: "# Report writer\n\nThe first instructions.",
      files: [],
      plugin: null,
    },
  });
  window.history.replaceState(
    null,
    "",
    "/app/customize/skills/custom-1?tab=contents&version=version-1"
  );
  render(<CustomizeSkillPage skillId="custom-1" />);

  expect(await screen.findByText("The first instructions.")).toBeVisible();
  expect(screen.queryByText("Write the report.")).not.toBeInTheDocument();
});

test("selecting a version that a stale list marks current keeps its URL", async () => {
  ownerRoutes({
    "/api/plugins/custom-1/versions": [
      {
        id: "version-2",
        version_number: 2,
        created_at: "2026-11-01T10:00:00Z",
        created_by_email: "me@example.com",
        is_current: false,
        review_status: "draft",
      },
      {
        id: "version-1",
        version_number: 1,
        created_at: "2026-10-01T10:00:00Z",
        created_by_email: "me@example.com",
        is_current: true,
        review_status: "draft",
      },
    ],
    "/api/plugins/custom-1/versions/version-1": {
      description: "The first description",
      instructions_markdown: "# Report writer\n\nThe first instructions.",
      files: [],
      plugin: null,
    },
  });
  window.history.replaceState(
    null,
    "",
    "/app/customize/skills/custom-1?tab=versions"
  );
  render(<CustomizeSkillPage skillId="custom-1" />);
  await setupUser().click(
    await screen.findByRole("row", { name: "Open version 1" })
  );

  expect(await screen.findByText("The first instructions.")).toBeVisible();
  expect(window.location.search).toBe("?tab=contents&version=version-1");
});

function ownerRoutes(extra: Record<string, unknown>) {
  const owner = detail({
    user_permission: "OWNER",
    current_version_id: "version-2",
  });
  return mockFetch({
    "/api/plugins/custom-1/edit": owner,
    "/api/plugins": { builtins: [], customs: [owner] },
    "/api/plugins/chat-skills": [],
    "/api/plugins/users-over-limit": { users: [] },
    ...extra,
  });
}

async function editDescription(description: string) {
  const user = setupUser();
  const editor = await screen.findByRole("textbox", {
    name: copy.contents.editorLabel,
  });
  await user.clear(editor);
  await user.type(
    editor,
    `---\nname: "report-writer"\ndescription: "${description}"\n---\n\nWrite it.`
  );
  return user;
}

test("a newer save by someone else keeps the draft and offers Reload", async () => {
  ownerRoutes({
    "PATCH /api/plugins/custom-1": () =>
      new Response(
        JSON.stringify({ error_code: "PLUGIN_VERSION_STALE", detail: "stale" }),
        { status: 409 }
      ),
  });
  window.history.replaceState(
    null,
    "",
    "/app/customize/skills/custom-1?edit=1"
  );
  render(<CustomizeSkillPage skillId="custom-1" />);
  const user = await editDescription("Mine.");
  await user.click(
    screen.getByRole("button", { name: copy.contents.saveVersion })
  );

  expect(
    await screen.findByText(messages.skills.editor.staleVersion.title)
  ).toBeVisible();
  expect(
    screen.getByRole("textbox", { name: copy.contents.editorLabel })
  ).toHaveValue(
    '---\nname: "report-writer"\ndescription: "Mine."\n---\n\nWrite it.'
  );
  expect(
    screen.getByRole("button", { name: copy.contents.saveVersion })
  ).toBeDisabled();
});

test("Reload drops the staged file changes with the text", async () => {
  ownerRoutes({
    "DELETE /api/plugins/custom-1/files?path=references%2Fguide.md&base_version_id=version-2":
      () =>
        new Response(
          JSON.stringify({
            error_code: "PLUGIN_VERSION_STALE",
            detail: "stale",
          }),
          { status: 409 }
        ),
  });
  window.history.replaceState(
    null,
    "",
    "/app/customize/skills/custom-1?edit=1"
  );
  render(<CustomizeSkillPage skillId="custom-1" />);
  const user = setupUser();
  await user.click(
    await screen.findByRole("button", { name: "references/guide.md" })
  );
  await user.click(
    screen.getByRole("button", { name: "Remove references/guide.md" })
  );
  const save = screen.getByRole("button", { name: copy.contents.saveVersion });
  await user.click(save);
  await user.click(
    await screen.findByRole("button", {
      name: messages.skills.editor.staleVersion.reload.label,
    })
  );

  expect(
    await screen.findByRole("button", { name: "references/guide.md" })
  ).toBeVisible();
  await waitFor(() => expect(save).toBeDisabled());
});

test("a failed refresh keeps the page and the editor", async () => {
  const toastError = jest.spyOn(toast, "error");
  let reads = 0;
  ownerRoutes({
    "/api/plugins/custom-1/edit": () => {
      reads += 1;
      return reads === 1
        ? detail({ user_permission: "OWNER", current_version_id: "version-2" })
        : new Response(JSON.stringify({ detail: "down" }), { status: 503 });
    },
    "PATCH /api/plugins/custom-1": () =>
      new Response(
        JSON.stringify({ error_code: "PLUGIN_VERSION_STALE", detail: "stale" }),
        { status: 409 }
      ),
  });
  window.history.replaceState(
    null,
    "",
    "/app/customize/skills/custom-1?edit=1"
  );
  render(<CustomizeSkillPage skillId="custom-1" />);
  const user = await editDescription("Mine.");
  await user.click(
    screen.getByRole("button", { name: copy.contents.saveVersion })
  );
  await user.click(
    await screen.findByRole("button", {
      name: messages.skills.editor.staleVersion.reload.label,
    })
  );

  await waitFor(() => expect(reads).toBeGreaterThan(1));
  expect(screen.queryByText(copy.loadFailed)).not.toBeInTheDocument();
  expect(screen.getByRole("tab", { name: /^Contents/ })).toBeVisible();
  await waitFor(() =>
    expect(toastError).toHaveBeenCalledWith(copy.contents.reloadFailed)
  );
  expect(
    screen.getByRole("textbox", { name: copy.contents.editorLabel })
  ).toHaveValue(
    '---\nname: "report-writer"\ndescription: "Mine."\n---\n\nWrite it.'
  );
  expect(
    screen.getByText(messages.skills.editor.staleVersion.title)
  ).toBeVisible();
});

test("a retry after a failed step sends only the steps left", async () => {
  let removals = 0;
  const fetchMock = ownerRoutes({
    "PATCH /api/plugins/custom-1": {
      ...detail({ user_permission: "OWNER" }),
      current_version_id: "version-3",
    },
    "DELETE /api/plugins/custom-1/files?path=references%2Fguide.md&base_version_id=version-3":
      () => {
        removals += 1;
        return removals === 1
          ? new Response(JSON.stringify({ detail: "busy" }), { status: 503 })
          : {
              ...detail({ user_permission: "OWNER" }),
              current_version_id: "version-4",
            };
      },
  });
  window.history.replaceState(
    null,
    "",
    "/app/customize/skills/custom-1?edit=1"
  );
  render(<CustomizeSkillPage skillId="custom-1" />);
  const user = await editDescription("Writes the weekly report.");
  await user.click(screen.getByRole("button", { name: "references/guide.md" }));
  await user.click(
    screen.getByRole("button", { name: "Remove references/guide.md" })
  );
  const save = screen.getByRole("button", { name: copy.contents.saveVersion });
  await user.click(save);
  await waitFor(() => expect(removals).toBe(1));
  await waitFor(() => expect(save).toBeEnabled());

  await user.click(save);
  await waitFor(() => expect(window.location.search).toBe("?tab=contents"));
  expect(
    fetchMock.mock.calls.filter(([, init]) => init?.method === "PATCH")
  ).toHaveLength(1);
  expect(removals).toBe(2);
});

test("a retry still removes a file from an upload that already went up", async () => {
  let removals = 0;
  ownerRoutes({
    "POST /api/plugins/custom-1/files": {
      ...detail({ user_permission: "OWNER" }),
      current_version_id: "version-3",
    },
    "DELETE /api/plugins/custom-1/files?path=b.md&base_version_id=version-3":
      () => {
        removals += 1;
        return removals === 1
          ? new Response(JSON.stringify({ detail: "busy" }), { status: 503 })
          : {
              ...detail({ user_permission: "OWNER" }),
              current_version_id: "version-4",
            };
      },
  });
  window.history.replaceState(
    null,
    "",
    "/app/customize/skills/custom-1?edit=1"
  );
  render(<CustomizeSkillPage skillId="custom-1" />);
  const user = setupUser();
  await user.click(await screen.findByRole("button", { name: "Stage pair" }));
  await user.click(screen.getByRole("button", { name: "b.md" }));
  await user.click(screen.getByRole("button", { name: "Remove b.md" }));
  const save = screen.getByRole("button", { name: copy.contents.saveVersion });
  await user.click(save);
  await waitFor(() => expect(removals).toBe(1));
  await waitFor(() => expect(save).toBeEnabled());

  await user.click(save);
  await waitFor(() => expect(removals).toBe(2));
});

test("leaving edits by a tab asks first", async () => {
  ownerRoutes({});
  window.history.replaceState(
    null,
    "",
    "/app/customize/skills/custom-1?edit=1"
  );
  render(<CustomizeSkillPage skillId="custom-1" />);
  const user = await editDescription("Changed.");
  await user.click(screen.getByRole("tab", { name: copy.tabs.overview }));

  expect(await screen.findByRole("dialog")).toBeVisible();
  expect(window.location.search).toBe("?edit=1");
});

test("leaving edits by the breadcrumb asks first", async () => {
  ownerRoutes({});
  window.history.replaceState(
    null,
    "",
    "/app/customize/skills/custom-1?edit=1"
  );
  render(<CustomizeSkillPage skillId="custom-1" />);
  const user = await editDescription("Changed.");
  await user.click(screen.getByRole("link", { name: /^Back to Skills/ }));

  expect(await screen.findByRole("dialog")).toBeVisible();
  expect(window.location.pathname).toBe("/app/customize/skills/custom-1");
});

test("a renamed skill in SKILL.md is refused before any save", async () => {
  const fetchMock = mockFetch({
    "/api/plugins/custom-1/edit": detail({ user_permission: "OWNER" }),
    "/api/plugins": {
      builtins: [],
      customs: [detail({ user_permission: "OWNER" })],
    },
  });
  const toastError = jest.spyOn(toast, "error");
  window.history.replaceState(
    null,
    "",
    "/app/customize/skills/custom-1?edit=1"
  );
  render(<CustomizeSkillPage skillId="custom-1" />);
  const user = setupUser();
  const editor = await screen.findByRole("textbox", {
    name: copy.contents.editorLabel,
  });
  await user.clear(editor);
  await user.type(editor, '---\nname: "other"\ndescription: "d"\n---\n\nbody');
  await user.click(
    screen.getByRole("button", { name: copy.contents.saveVersion })
  );
  expect(toastError).toHaveBeenCalledWith(
    'The name must stay "report-writer".'
  );
  expect(
    fetchMock.mock.calls.some(([, init]) => init?.method === "PATCH")
  ).toBe(false);
});

test("an admin who changes tabs stays on the admin skill page", async () => {
  open(
    detail({
      user_permission: "OWNER",
      owner: { id: "user-me", email: "me@example.com" },
    }),
    "/admin/skills/custom-1",
    "admin"
  );
  const user = setupUser();
  await user.click(await screen.findByRole("tab", { name: /^Contents/ }));
  await waitFor(() =>
    expect(window.location.pathname + window.location.search).toBe(
      "/admin/skills/custom-1?tab=contents"
    )
  );
});

test("a failed preview shows the error in Contents", async () => {
  const viewer = detail({
    user_permission: "VIEWER",
    owner: { id: "other", email: "other@example.com" },
  });
  mockFetch({
    "/api/plugins": { builtins: [], customs: [viewer] },
    "/api/plugins/custom-1/preview": () =>
      new Response(JSON.stringify({ detail: "down" }), { status: 503 }),
  });
  window.history.replaceState(null, "", "/app/customize/skills/custom-1");
  render(<CustomizeSkillPage skillId="custom-1" />);
  await setupUser().click(
    await screen.findByRole("tab", { name: /^Contents/ })
  );
  expect(await screen.findByText(copy.contents.loadFailed)).toBeVisible();
});

test("Install turns on an organization skill the user has not installed", async () => {
  const fetchMock = open(
    detail({
      user_permission: "VIEWER",
      owner: { id: "other", email: "other@example.com" },
      published_version_number: 1,
      enabled: false,
      can_toggle: true,
    })
  );
  await setupUser().click(
    await screen.findByRole("button", {
      name: messages.customize.skills.menu.install,
    })
  );
  expect(
    requestBody(fetchMock, "PUT", "/api/plugins/custom-1/enabled")
  ).toEqual({ enabled: true });
});

test("an owner restores a version from the Versions tab", async () => {
  const fetchMock = open(
    detail({
      user_permission: "OWNER",
      owner: { id: "user-me", email: "me@example.com" },
      current_version_id: "version-2",
      current_version_number: 2,
    })
  );
  const user = setupUser();
  await user.click(
    await screen.findByRole("tab", { name: copy.tabs.versions })
  );
  await user.click(
    await screen.findByRole("button", { name: "Restore version 1" })
  );
  expect(
    requestBody(
      fetchMock,
      "POST",
      "/api/plugins/custom-1/versions/version-1/restore"
    )
  ).toEqual({ base_version_id: "version-2" });
});

test("a skill synced from GitHub offers no content changes, and says why", async () => {
  open(
    detail({
      user_permission: "OWNER",
      owner: { id: "user-me", email: "me@example.com" },
      can_delete: false,
      content_locked: true,
      marketplace: {
        id: "market-1",
        name: "acme/plugins",
        kind: "github",
        repository: "acme/plugins",
        personal: false,
      },
    }),
    "/app/customize/skills/custom-1?edit=1"
  );
  const user = setupUser();
  const lockedCopy = messages.skills.modals.versions.locked;

  expect(
    await screen.findByRole("tab", { name: copy.tabs.overview })
  ).toHaveAttribute("aria-selected", "true");
  await user.click(screen.getByRole("tab", { name: "Contents · 2" }));
  expect(await screen.findByText(lockedCopy)).toBeVisible();
  expect(
    screen.queryByRole("button", { name: copy.contents.edit })
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: copy.contents.saveVersion })
  ).not.toBeInTheDocument();

  expect(screen.getByRole("button", { name: copy.share })).toBeVisible();
  expect(
    screen.queryByRole("button", { name: copy.menu })
  ).not.toBeInTheDocument();

  await user.click(screen.getByRole("tab", { name: copy.tabs.versions }));
  expect(await screen.findByText("v1")).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "Restore version 1" })
  ).not.toBeInTheDocument();
});

test("an uploaded plugin opens its admin plugin page without skill-only requests", async () => {
  window.history.replaceState(null, "", "/admin/skills/custom-1");
  const plugin = customFixture({
    id: "custom-1",
    name: "review-kit",
    kind: "plugin",
    user_permission: "OWNER",
  });
  const fetchMock = mockFetch({
    "/api/plugins": { builtins: [], customs: [plugin] },
  });
  render(<CustomizeSkillPage skillId="custom-1" from="admin" />);
  await waitFor(() =>
    expect(window.location.pathname).toBe("/admin/plugins/custom-1")
  );
  expect(
    fetchMock.mock.calls
      .map(([input]) => String(input))
      .filter((url) => url.startsWith("/api/plugins/"))
  ).toEqual([]);
});

test("a failed delete from Uninstall with an empty error message shows the fallback toast", async () => {
  const fetchMock = open(
    detail({
      user_permission: "OWNER",
      owner: { id: "user-me", email: "me@example.com" },
      can_delete: true,
    })
  );
  const error = jest.spyOn(toast, "error");
  const user = setupUser();

  // Uninstall deletes a skill the user can delete.
  await user.click(
    await screen.findByRole("button", {
      name: messages.customize.skills.menu.uninstall,
    })
  );
  const route = fetchMock.getMockImplementation();
  fetchMock.mockImplementation(async (input, init) => {
    if (init?.method === "DELETE")
      return new Response(JSON.stringify({ detail: "" }), { status: 500 });
    if (!route) throw new Error("No fetch mock");
    return route(input, init);
  });
  await user.click(
    await screen.findByRole("button", {
      name: messages.skills.editor.deleteModal.label,
    })
  );

  await waitFor(() =>
    expect(error).toHaveBeenCalledWith(
      messages.skills.editor.toasts.deleteFailed
    )
  );
  expect(window.location.pathname).toBe("/app/customize/skills/custom-1");
});

test("a skill that does not load says which skill keeps its name", async () => {
  open(
    detail({
      user_permission: "VIEWER",
      owner: { id: "other", email: "other@example.com" },
      name_in_use: {
        name: "report-writer",
        used_by_plugin: "report-writer",
        used_by_source: "alice@acme.com",
      },
    })
  );

  expect(
    await screen.findByText(
      "Not loaded: report-writer is already used by report-writer (alice@acme.com)"
    )
  ).toBeVisible();
});

test("an owner can uninstall a skill that is not installed from the menu", async () => {
  open(
    detail({
      user_permission: "OWNER",
      owner: { id: "user-me", email: "me@example.com" },
      can_delete: true,
      enabled: false,
    })
  );
  const user = setupUser();

  // The header offers Install, so Uninstall is in the menu.
  await screen.findByRole("button", {
    name: messages.customize.skills.menu.install,
  });
  await user.click(screen.getByRole("button", { name: copy.menu }));
  await user.click(
    await screen.findByRole("menuitem", {
      name: messages.customize.skills.menu.uninstall,
    })
  );

  expect(
    await screen.findByRole("button", {
      name: messages.skills.editor.deleteModal.label,
    })
  ).toBeVisible();
});

// ---------------------------------------------------------------------------
// Install: optimistic state and rollback

describe("Install", () => {
  const installCopy = messages.customize.skills.menu;

  /** Opens an organization skill the user can view and install, with the
   * PUT to turn it on answered by `enable`. */
  function openInstallable(
    enable: (init?: RequestInit) => unknown,
    others: CustomSkill[] = []
  ) {
    window.history.replaceState(null, "", "/app/customize/skills/custom-1");
    const skill = customFixture({
      user_permission: "VIEWER",
      owner: { id: "other", email: "other@example.com" },
      published_version_number: 1,
      enabled: false,
      can_toggle: true,
    });
    const fetchMock = mockFetch({
      "/api/plugins": { builtins: [], customs: [skill, ...others] },
      "/api/plugins/custom-1/preview": {
        source: "custom",
        id: "custom-1",
        name: skill.name,
        description: skill.description,
        author_email: null,
        instructions_markdown: "# Report writer",
        files: [],
      },
      "PUT /api/plugins/custom-1/enabled": enable,
    });
    render(<CustomizeSkillPage skillId="custom-1" />);
    return { fetchMock, skill };
  }

  function failure(status: number, body: object): Response {
    return new Response(JSON.stringify(body), { status });
  }

  test("shows the skill installed and pending until the server answers", async () => {
    const answer = deferred<unknown>();
    const { skill } = openInstallable(() => answer.promise);
    const user = setupUser();

    await user.click(
      await screen.findByRole("button", { name: installCopy.install })
    );
    const uninstall = screen.getByRole("button", {
      name: installCopy.uninstall,
    });
    expect(uninstall).toBeDisabled();

    answer.resolve({ ...skill, enabled: true });
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: installCopy.uninstall })
      ).toBeEnabled()
    );
  });

  test("a failed install rolls back and shows the error", async () => {
    const error = jest.spyOn(toast, "error");
    openInstallable(() => failure(500, { detail: "Preference update failed" }));
    const user = setupUser();

    await user.click(
      await screen.findByRole("button", { name: installCopy.install })
    );

    await waitFor(() =>
      expect(error).toHaveBeenCalledWith("Preference update failed")
    );
    expect(
      screen.getByRole("button", { name: installCopy.install })
    ).toBeEnabled();
  });

  test("an install past the skill limit tells the user the limit", async () => {
    const error = jest.spyOn(toast, "error");
    openInstallable(() =>
      failure(413, {
        error_code: "SKILL_LIMIT_EXCEEDED",
        detail: "Refused",
        skill_limit: {
          usage: { bytes: 520 * 1024 * 1024, files: 140 },
          max_bytes: 500 * 1024 * 1024,
          max_files: 5000,
        },
      })
    );

    await setupUser().click(
      await screen.findByRole("button", { name: installCopy.install })
    );

    await waitFor(() =>
      expect(error).toHaveBeenCalledWith(
        "This change puts you past the skill limit of 500 MB or 5,000 files. Turn off skills you do not use, then try again."
      )
    );
  });
});
