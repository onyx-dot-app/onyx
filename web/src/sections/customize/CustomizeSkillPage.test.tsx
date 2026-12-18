import {
  cleanup,
  deferred,
  expectFillsPage,
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import { toast } from "@opal/layouts";
import { mockFetch, requestBody } from "@tests/setup/integrationTestUtils";
import { headerActionNames, headerActions } from "@tests/setup/detailHeader";
import CustomizeSkillPage from "@/sections/customize/CustomizeSkillPage";
import messages from "@/i18n/messages/en.json";
import {
  builtinFixture,
  customFixture,
  ORGANIZATION_LIBRARY,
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
let mockIsGlobalHolder = false;
jest.mock("@/lib/permissions/hooks", () => ({
  usePermissionAuthority: () => ({
    isGlobalHolder: mockIsGlobalHolder,
    isScopedManager: false,
  }),
}));
afterEach(() => {
  mockIsGlobalHolder = false;
});
// The staged upload below is not a real ZIP.
jest.mock("@/lib/skills/bundleUpload", () => ({
  ...jest.requireActual("@/lib/skills/bundleUpload"),
  readUploadedFileText: async () => null,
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
let mockAdminCapabilities: string[] = [];
jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({
    user: { id: "user-me", email: "me@example.com" },
    adminCapabilities: mockAdminCapabilities,
  }),
}));
afterEach(() => {
  mockAdminCapabilities = [];
});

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
  from?: "admin",
  routes: Record<string, unknown> = {}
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
    "POST /api/plugins/custom-1/publish": {
      ...skill,
      published_version_number: skill.current_version_number,
    },
    "POST /api/plugins/custom-1/versions/version-1/restore": {
      ...skill,
      current_version_id: "version-3",
      current_version_number: 3,
    },
    ...routes,
  });
  render(<CustomizeSkillPage skillId="custom-1" from={from} />);
  return fetchMock;
}

afterEach(() => jest.restoreAllMocks());

test("an owner sees Overview and Contents, and no Versions tab", async () => {
  open(
    detail({
      user_permission: "OWNER",
      owner: { id: "user-me", email: "me@example.com" },
    })
  );
  expect(
    await screen.findByRole("tab", { name: copy.tabs.overview })
  ).toHaveAttribute("aria-selected", "true");
  expect(screen.getByRole("tab", { name: "Contents · 2" })).toBeVisible();
  expect(screen.getAllByRole("tab")).toHaveLength(2);
  expect(
    screen.queryByRole("tab", { name: /Versions/ })
  ).not.toBeInTheDocument();
});

test("the header names the organization for a skill with no owner", async () => {
  open(detail({ owner: null, user_permission: "VIEWER" }));

  expect(
    await screen.findByText(new RegExp(`^${copy.ownerOrganization} · v`))
  ).toBeVisible();
});

test("the version picker shows each version's author, date and status", async () => {
  ownerRoutes({
    "/api/plugins/custom-1/versions": [
      {
        id: "version-2",
        version_number: 2,
        created_at: "2026-11-01T10:00:00Z",
        created_by_email: "me@example.com",
        is_current: true,
        review_status: "pending",
        manifest_version: null,
      },
      {
        id: "version-1",
        version_number: 1,
        created_at: "2026-10-01T10:00:00Z",
        created_by_email: "alice@example.com",
        is_current: false,
        review_status: "published",
        manifest_version: "1.4.0",
      },
    ],
  });
  window.history.replaceState(
    null,
    "",
    "/app/customize/skills/custom-1?tab=contents"
  );
  render(<CustomizeSkillPage skillId="custom-1" />);
  const user = setupUser();
  await user.click(
    await screen.findByRole("button", { name: copy.contents.versionPicker })
  );

  const versionsCopy = messages.skills.modals.versions;
  const current = screen.getByRole("option", { name: /^v2/ });
  expect(within(current).getByText(versionsCopy.currentBadge)).toBeVisible();
  expect(within(current).getByText(versionsCopy.status.pending)).toBeVisible();
  expect(
    within(current).getByText(/^me@example\.com · Nov 1, 2026/)
  ).toBeVisible();
  const older = screen.getByRole("option", { name: /^v1/ });
  expect(within(older).getByText(versionsCopy.status.published)).toBeVisible();
  expect(
    within(older).queryByText(versionsCopy.currentBadge)
  ).not.toBeInTheDocument();
  expect(
    within(older).getByText(/^1\.4\.0 · alice@example\.com · Oct 1, 2026/)
  ).toBeVisible();
});

test("a version an admin did not approve shows Not approved and the reason", async () => {
  const denied = detail({
    user_permission: "OWNER",
    current_version_id: "version-2",
    current_version_number: 2,
    published_version_number: 1,
    denied_review: { version_number: 2, reason: "Remove the API key." },
  });
  ownerRoutes({
    "/api/plugins/custom-1/edit": denied,
    "/api/plugins": { builtins: [], customs: [denied] },
    "/api/plugins/custom-1/versions": [
      {
        id: "version-2",
        version_number: 2,
        created_at: "2026-11-01T10:00:00Z",
        created_by_email: "me@example.com",
        is_current: true,
        review_status: "denied",
        manifest_version: null,
      },
      {
        id: "version-1",
        version_number: 1,
        created_at: "2026-10-01T10:00:00Z",
        created_by_email: "me@example.com",
        is_current: false,
        review_status: "published",
        manifest_version: null,
      },
    ],
  });
  window.history.replaceState(
    null,
    "",
    "/app/customize/skills/custom-1?tab=contents"
  );
  render(<CustomizeSkillPage skillId="custom-1" />);
  const user = setupUser();

  expect(
    await screen.findByText("Version 2 was not approved: Remove the API key.")
  ).toBeVisible();
  await user.click(
    screen.getByRole("button", { name: copy.contents.versionPicker })
  );
  const versionsCopy = messages.skills.modals.versions;
  const current = screen.getByRole("option", { name: /^v2/ });
  expect(within(current).getByText(versionsCopy.status.denied)).toBeVisible();
});

test("the picker opens an older version, read-only, under a Viewing bar", async () => {
  open(
    detail({
      user_permission: "OWNER",
      owner: { id: "user-me", email: "me@example.com" },
    }),
    "/app/customize/skills/custom-1?tab=contents"
  );
  const user = setupUser();
  await user.click(
    await screen.findByRole("button", { name: copy.contents.versionPicker })
  );
  await user.click(screen.getByRole("option", { name: /^v1/ }));

  expect(await screen.findByText("The first instructions.")).toBeVisible();
  expect(window.location.search).toBe("?tab=contents&version=version-1");
  expect(screen.getByText("Viewing version 1")).toBeVisible();
  expect(
    screen.getByRole("button", { name: "Restore version 1" })
  ).toBeVisible();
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
  await user.click(screen.getByRole("option", { name: /^v2/ }));
  expect(await screen.findByText("Write the report.")).toBeVisible();
  expect(window.location.search).toBe("?tab=contents");
  expect(
    screen.getByRole("button", { name: copy.contents.edit })
  ).toBeVisible();
  expect(screen.queryByText("Viewing version 1")).not.toBeInTheDocument();
});

test("Back to current leaves an older version for the current one", async () => {
  open(
    detail({
      user_permission: "OWNER",
      owner: { id: "user-me", email: "me@example.com" },
    }),
    "/app/customize/skills/custom-1?tab=contents&version=version-1"
  );
  const user = setupUser();
  expect(await screen.findByText("The first instructions.")).toBeVisible();
  await user.click(
    screen.getByRole("button", { name: copy.contents.backToCurrent })
  );

  expect(await screen.findByText("Write the report.")).toBeVisible();
  expect(window.location.search).toBe("?tab=contents");
  expect(screen.queryByText("Viewing version 1")).not.toBeInTheDocument();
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
  expect(screen.getByText(messages.customize.detail.description)).toBeVisible();
  expect(
    screen.getByText("Draft a structured report from notes.")
  ).toBeVisible();
  expect(screen.queryByText("Write the report.")).not.toBeInTheDocument();
});

test("a Required skill's Overview leaves out an audience that repeats its Required badge", async () => {
  open(
    detail({
      public_permission: "VIEWER",
      installation_policy: "REQUIRED",
      required_for_user: true,
    })
  );

  expect(
    await screen.findByText("Draft a structured report from notes.")
  ).toBeVisible();
  expect(screen.getByText("Required")).toBeVisible();
  expect(screen.queryByText("Audience")).not.toBeInTheDocument();
});

test("a Required skill with errors keeps its audience: Has errors takes the badge's place", async () => {
  open(
    detail({
      public_permission: "VIEWER",
      installation_policy: "REQUIRED",
      required_for_user: true,
      is_valid: false,
    })
  );

  expect(
    await screen.findByText("Draft a structured report from notes.")
  ).toBeVisible();
  expect(
    screen.getByText(messages.customize.detail.status.invalid)
  ).toBeVisible();
  expect(screen.getByText("Audience")).toBeVisible();
});

test("a built-in skill opens read-only, with its SKILL.md on Contents", async () => {
  // A built-in's id differs per deployment; its name is its built-in id.
  const id = "999586e6-4424-4466-ae16-872be3c8b42b";
  window.history.replaceState(null, "", `/app/customize/skills/${id}`);
  mockFetch({
    "/api/plugins": {
      builtins: [builtinFixture({ id, name: "pptx" })],
      customs: [],
    },
    [`/api/plugins/${id}/preview`]: {
      source: "builtin",
      id,
      name: "pptx",
      description: "Build PowerPoint decks.",
      author_email: null,
      instructions_markdown:
        "# pptx\n\nMake the deck. Read [charts.md](charts.md#data), [the docs](https://example.com/pptx) and [the guide](guide.md).",
      files: [{ path: "charts.md", size: 20 }],
    },
    [`/api/plugins/${id}/file?path=charts.md`]: {
      text: "# Charts\n\nPlot real data.",
    },
  });
  render(<CustomizeSkillPage skillId={id} />);
  const user = setupUser();

  expect(await screen.findByText("Build PowerPoint decks.")).toBeVisible();
  // The page names a built-in by its display name, and has no audience.
  expect(
    screen.getByRole("heading", { name: messages.customize.builtinNames.pptx })
  ).toBeVisible();
  // The Source fact uses the catalog's name for Onyx's skills.
  expect(
    screen.getByText(messages.customize.catalog.placement.source.onyx)
  ).toBeVisible();
  expect(
    screen.getByText(messages.customize.catalog.state.alwaysOn)
  ).toBeVisible();
  expect(screen.queryByText("Audience")).not.toBeInTheDocument();
  expect(
    screen.queryByRole("tab", { name: /Versions/ })
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: copy.share })
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: /More/ })
  ).not.toBeInTheDocument();

  await user.click(screen.getByRole("tab", { name: /^Contents/ }));
  expect(await screen.findByText(/Make the deck\./)).toBeVisible();
  expect(
    screen.queryByRole("button", { name: copy.contents.edit })
  ).not.toBeInTheDocument();
  // A link to a file the skill does not have goes nowhere, so it is text.
  expect(screen.getByText(/and the guide\.$/)).toBeVisible();
  expect(
    screen.queryByRole("link", { name: "the guide" })
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "the guide" })
  ).not.toBeInTheDocument();
  expect(screen.getByRole("link", { name: "the docs" })).toHaveAttribute(
    "target",
    "_blank"
  );

  // The file tree holds the supporting file, and the link in SKILL.md
  // opens it.
  expect(screen.getByRole("treeitem", { name: "charts.md" })).toBeVisible();
  await user.click(
    within(screen.getByText(/Make the deck\./)).getByRole("button", {
      name: "charts.md",
    })
  );
  expect(await screen.findByText("Plot real data.")).toBeVisible();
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
    screen.queryByRole("tab", { name: /Versions/ })
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: copy.share })
  ).not.toBeInTheDocument();
});

test("a viewer opens a supporting file on the Contents tab", async () => {
  open(
    detail({
      user_permission: "VIEWER",
      owner: { id: "other", email: "other@example.com" },
    }),
    "/app/customize/skills/custom-1?tab=contents",
    undefined,
    {
      "/api/plugins/custom-1/file?path=references%2Fguide.md": {
        text: "Read the guide.",
      },
    }
  );
  const user = setupUser();
  await user.click(await screen.findByRole("treeitem", { name: "guide.md" }));
  expect(await screen.findByText("Read the guide.")).toBeVisible();
});

test("the file tree and viewer take the height left in the window", async () => {
  open(
    detail({
      user_permission: "VIEWER",
      owner: { id: "other", email: "other@example.com" },
    }),
    "/app/customize/skills/custom-1?tab=contents"
  );
  const tree = await screen.findByRole("tree", { name: "Skill files" });
  const card = tree.closest(".opal-card");
  expect(card).not.toBeNull();
  expectFillsPage(card);
  // The page grows past the window, so the card keeps its 24rem minimum and
  // the page scrolls, with the body's padding below the card.
  const page = document.getElementById("page-wrapper-scroll-container")
    ?.firstElementChild?.firstElementChild;
  expect(page).toHaveClass("min-h-full");
  expect(page).not.toHaveClass("h-full");
  expect(card?.closest(".pb-18")).toHaveClass("min-h-full");
  const row = within(card as HTMLElement)
    .getByRole("separator")
    .closest("[style*='min-height']");
  expect(row).toHaveStyle({ minHeight: "24rem" });
});

test("a skill another user shared names them as its Source, as its row does", async () => {
  open(
    detail({
      user_permission: "VIEWER",
      owner: { id: "other", email: "other@example.com" },
      marketplace: null,
    })
  );
  expect(await screen.findByText("Shared by other@example.com")).toBeVisible();
});

test("an organization skill's header names the organization, also for its owner", async () => {
  open(
    detail({
      user_permission: "OWNER",
      owner: { id: "user-me", email: "me@example.com" },
      marketplace: ORGANIZATION_LIBRARY,
    })
  );
  expect(await screen.findByText(/^by your organization · v/)).toBeVisible();
  expect(screen.queryByText(/^by you · /)).not.toBeInTheDocument();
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
  await user.click(screen.getByRole("treeitem", { name: "guide.md" }));
  await user.click(
    screen.getByRole("button", {
      name: "Remove references/guide.md",
    })
  );
  expect(
    screen.queryByRole("treeitem", { name: "guide.md" })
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

test("a dot on the Contents tab shows a publish request waits for review", async () => {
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

  const contentsTab = await screen.findByRole("tab", { name: /^Contents/ });
  expect(
    within(contentsTab).getByRole("img", {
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
    "/app/customize/skills/custom-1?tab=contents"
  );
  render(<CustomizeSkillPage skillId="custom-1" />);
  const user = setupUser();
  await user.click(
    await screen.findByRole("button", { name: copy.contents.versionPicker })
  );
  await user.click(screen.getByRole("option", { name: /^v1/ }));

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
  await user.click(await screen.findByRole("treeitem", { name: "guide.md" }));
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
    await screen.findByRole("treeitem", { name: "guide.md" })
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
  await user.click(screen.getByRole("treeitem", { name: "guide.md" }));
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
  await user.click(screen.getByRole("treeitem", { name: "b.md" }));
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

test("leaving edits by the title trail asks first", async () => {
  ownerRoutes({});
  window.history.replaceState(
    null,
    "",
    "/app/customize/skills/custom-1?edit=1"
  );
  render(<CustomizeSkillPage skillId="custom-1" />);
  const user = await editDescription("Changed.");
  await user.click(screen.getByRole("link", { name: "Skills" }));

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

test("the admin skill page has no gear: its Contents tab has Edit", async () => {
  open(
    detail({
      user_permission: "OWNER",
      owner: { id: "user-me", email: "me@example.com" },
      can_delete: true,
    }),
    "/admin/skills/custom-1",
    "admin"
  );

  expect(
    await screen.findByRole("button", { name: "Delete skill" })
  ).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "Edit skill" })
  ).not.toBeInTheDocument();
  expect(headerActionNames()[0]).toBe("Delete skill");
  await setupUser().click(screen.getByRole("tab", { name: /^Contents/ }));
  expect(
    await screen.findByRole("button", { name: copy.contents.edit })
  ).toBeVisible();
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
      name: messages.customize.catalog.placement.actions.enable,
    })
  );
  expect(
    requestBody(fetchMock, "PUT", "/api/plugins/custom-1/enabled")
  ).toEqual({ enabled: true });
});

test("Restore on an older version restores it and shows the new current version", async () => {
  const fetchMock = open(
    detail({
      user_permission: "OWNER",
      owner: { id: "user-me", email: "me@example.com" },
      current_version_id: "version-2",
      current_version_number: 2,
    }),
    "/app/customize/skills/custom-1?tab=contents&version=version-1"
  );
  const success = jest.spyOn(toast, "success");
  const user = setupUser();
  await user.click(
    await screen.findByRole("button", { name: "Restore version 1" })
  );

  await waitFor(() => expect(window.location.search).toBe("?tab=contents"));
  expect(
    requestBody(
      fetchMock,
      "POST",
      "/api/plugins/custom-1/versions/version-1/restore"
    )
  ).toEqual({ base_version_id: "version-2" });
  expect(success).toHaveBeenCalledWith("Restored version 1 as version 3.");
  expect(screen.queryByText("Viewing version 1")).not.toBeInTheDocument();
});

test("a restore whose new contents fail to load stays on the older version", async () => {
  const skill = detail({
    user_permission: "OWNER",
    owner: { id: "user-me", email: "me@example.com" },
  });
  let detailLoads = 0;
  open(
    skill,
    "/app/customize/skills/custom-1?tab=contents&version=version-1",
    undefined,
    {
      "/api/plugins/custom-1/edit": () =>
        ++detailLoads === 1 ? skill : new Response("{}", { status: 500 }),
    }
  );
  const failed = jest.spyOn(toast, "error");
  const user = setupUser();
  await user.click(
    await screen.findByRole("button", { name: "Restore version 1" })
  );

  await waitFor(() =>
    expect(failed).toHaveBeenCalledWith(copy.contents.loadFailed)
  );
  await waitFor(() =>
    expect(
      screen.getByRole("button", { name: "Restore version 1" })
    ).toBeEnabled()
  );
  expect(window.location.search).toBe("?tab=contents&version=version-1");
  expect(screen.getByText("Viewing version 1")).toBeVisible();
});

test("versions that fail to load show an error and Retry on Contents", async () => {
  open(
    detail({
      user_permission: "OWNER",
      owner: { id: "user-me", email: "me@example.com" },
    }),
    "/app/customize/skills/custom-1?tab=contents",
    undefined,
    {
      "/api/plugins/custom-1/versions": () =>
        new Response("{}", { status: 500 }),
    }
  );

  expect(
    await screen.findByText(messages.skills.modals.versions.loadError.title)
  ).toBeVisible();
  expect(
    screen.getByRole("button", { name: copy.contents.retry })
  ).toBeVisible();
});

test("a viewer whose versions fail to load keeps the contents and gets Retry", async () => {
  let failing = true;
  const fetchMock = open(
    detail({ user_permission: "VIEWER", owner: { id: "o", email: "o@x.io" } }),
    "/app/customize/skills/custom-1?tab=contents",
    undefined,
    {
      "/api/plugins/custom-1/versions": () =>
        failing
          ? new Response(JSON.stringify({ detail: "down" }), { status: 503 })
          : [],
    }
  );
  expect(await screen.findByText(/Write the report/)).toBeVisible();
  expect(
    screen.getByText(messages.skills.modals.versions.loadError.title)
  ).toBeVisible();
  failing = false;
  const calls = () =>
    fetchMock.mock.calls.filter(
      ([input]) => String(input) === "/api/plugins/custom-1/versions"
    ).length;
  const before = calls();
  await setupUser().click(
    screen.getByRole("button", { name: copy.contents.retry })
  );
  await waitFor(() => expect(calls()).toBe(before + 1));
  await waitFor(() =>
    expect(
      screen.queryByText(messages.skills.modals.versions.loadError.title)
    ).not.toBeInTheDocument()
  );
});

test("a saved ?tab=versions link opens Contents", async () => {
  open(
    detail({
      user_permission: "OWNER",
      owner: { id: "user-me", email: "me@example.com" },
    }),
    "/app/customize/skills/custom-1?tab=versions"
  );

  expect(await screen.findByRole("tab", { name: /^Contents/ })).toHaveAttribute(
    "aria-selected",
    "true"
  );
});

test("Publish update shows beside the picker when the current version is unpublished", async () => {
  const fetchMock = open(
    detail({
      user_permission: "OWNER",
      owner: { id: "user-me", email: "me@example.com" },
      current_version_id: "version-2",
      current_version_number: 2,
      published_version_number: 1,
    }),
    "/app/customize/skills/custom-1?tab=contents"
  );
  const user = setupUser();
  const publishLabel = messages.skills.modals.versions.publishUpdate.label;
  await user.click(await screen.findByRole("button", { name: publishLabel }));

  await waitFor(() =>
    expect(
      requestBody(fetchMock, "POST", "/api/plugins/custom-1/publish")
    ).toEqual({ base_version_id: "version-2" })
  );

  // Not on an older version.
  await user.click(
    screen.getByRole("button", { name: copy.contents.versionPicker })
  );
  await user.click(screen.getByRole("option", { name: /^v1/ }));
  expect(await screen.findByText("Viewing version 1")).toBeVisible();
  expect(
    screen.queryByRole("button", { name: publishLabel })
  ).not.toBeInTheDocument();
});

test("Publish update publishes the version on show, not a newer one in the list", async () => {
  const skill = detail({
    user_permission: "OWNER",
    owner: { id: "user-me", email: "me@example.com" },
    current_version_id: "version-2",
    current_version_number: 2,
    published_version_number: 1,
  });
  const fetchMock = open(
    skill,
    "/app/customize/skills/custom-1?tab=contents",
    undefined,
    {
      // Another editor saved version 3; the list has it, the page does not.
      "/api/plugins/custom-1/versions": [
        {
          id: "version-3",
          version_number: 3,
          created_at: "2026-11-02T10:00:00Z",
          created_by_email: "other@example.com",
          is_current: true,
          review_status: "draft",
        },
        {
          id: "version-2",
          version_number: 2,
          created_at: "2026-11-01T10:00:00Z",
          created_by_email: "me@example.com",
          is_current: false,
          review_status: "draft",
        },
      ],
    }
  );
  const user = setupUser();
  await user.click(
    await screen.findByRole("button", {
      name: messages.skills.modals.versions.publishUpdate.label,
    })
  );

  await waitFor(() =>
    expect(
      requestBody(fetchMock, "POST", "/api/plugins/custom-1/publish")
    ).toEqual({ base_version_id: "version-2" })
  );
});

test("a built-in the deployment turned off shows why, not Always on", async () => {
  const id = "999586e6-4424-4466-ae16-872be3c8b42b";
  window.history.replaceState(null, "", `/app/customize/skills/${id}`);
  mockFetch({
    "/api/plugins": {
      builtins: [
        builtinFixture({
          id,
          name: "pptx",
          is_available: false,
          unavailable_reason: "Browser runtime is not enabled.",
        }),
      ],
      customs: [],
    },
    [`/api/plugins/${id}/preview`]: {
      source: "builtin",
      id,
      name: "pptx",
      description: "Build PowerPoint decks.",
      author_email: null,
      instructions_markdown: "# pptx",
      files: [],
    },
  });
  render(<CustomizeSkillPage skillId={id} />);

  expect(
    await screen.findByText("Browser runtime is not enabled.")
  ).toBeVisible();
  expect(
    screen.queryByText(messages.customize.catalog.state.alwaysOn)
  ).not.toBeInTheDocument();
});

test("a current version waiting for review says so beside the picker", async () => {
  open(
    detail({
      user_permission: "OWNER",
      owner: { id: "user-me", email: "me@example.com" },
      current_version_id: "version-2",
      current_version_number: 2,
      published_version_number: 1,
      pending_version_number: 2,
    }),
    "/app/customize/skills/custom-1?tab=contents",
    undefined,
    {
      "/api/plugins/custom-1/versions": [
        {
          id: "version-2",
          version_number: 2,
          created_at: "2026-11-01T10:00:00Z",
          created_by_email: "me@example.com",
          is_current: true,
          review_status: "pending",
        },
        {
          id: "version-1",
          version_number: 1,
          created_at: "2026-10-01T10:00:00Z",
          created_by_email: "me@example.com",
          is_current: false,
          review_status: "published",
        },
      ],
    }
  );

  expect(
    await screen.findByText(
      "An admin is reviewing v2. The organization keeps using v1 until the request is approved."
    )
  ).toBeVisible();
  expect(
    screen.queryByRole("button", {
      name: messages.skills.modals.versions.publishUpdate.label,
    })
  ).not.toBeInTheDocument();
});

test("a version saved after the one in review shows the review note and Publish update", async () => {
  open(
    detail({
      user_permission: "OWNER",
      owner: { id: "user-me", email: "me@example.com" },
      current_version_id: "version-3",
      current_version_number: 3,
      published_version_number: 1,
      pending_version_number: 2,
    }),
    "/app/customize/skills/custom-1?tab=contents",
    undefined,
    {
      "/api/plugins/custom-1/versions": [
        {
          id: "version-3",
          version_number: 3,
          created_at: "2026-11-02T10:00:00Z",
          created_by_email: "me@example.com",
          is_current: true,
          review_status: "draft",
        },
        {
          id: "version-2",
          version_number: 2,
          created_at: "2026-11-01T10:00:00Z",
          created_by_email: "me@example.com",
          is_current: false,
          review_status: "pending",
        },
      ],
    }
  );

  expect(
    await screen.findByText(
      "An admin is reviewing v2. The organization keeps using v1 until the request is approved."
    )
  ).toBeVisible();
  expect(
    screen.getByRole("button", {
      name: messages.skills.modals.versions.publishUpdate.label,
    })
  ).toBeVisible();
});

test("an editor who cannot publish is told who can, where Publish update would be", async () => {
  open(
    detail({
      user_permission: "EDITOR",
      owner: { id: "user-owner", email: "owner@example.com" },
      current_version_id: "version-2",
      current_version_number: 2,
      published_version_number: 1,
    }),
    "/app/customize/skills/custom-1?tab=contents"
  );

  expect(
    await screen.findByText(
      messages.skills.modals.versions.publishUpdate.ownerOnly
    )
  ).toBeVisible();
  expect(
    screen.queryByRole("button", {
      name: messages.skills.modals.versions.publishUpdate.label,
    })
  ).not.toBeInTheDocument();
});

test("Publish update does not show when the current version is published", async () => {
  open(
    detail({
      user_permission: "OWNER",
      owner: { id: "user-me", email: "me@example.com" },
      current_version_id: "version-2",
      current_version_number: 2,
      published_version_number: 2,
    }),
    "/app/customize/skills/custom-1?tab=contents"
  );
  expect(
    await screen.findByRole("button", { name: copy.contents.versionPicker })
  ).toBeVisible();
  expect(
    screen.queryByRole("button", {
      name: messages.skills.modals.versions.publishUpdate.label,
    })
  ).not.toBeInTheDocument();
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
    screen.queryByRole("button", { name: /More/ })
  ).not.toBeInTheDocument();

  await user.click(
    screen.getByRole("button", { name: copy.contents.versionPicker })
  );
  await user.click(screen.getByRole("option", { name: /^v1/ }));
  expect(await screen.findByText("Viewing version 1")).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "Restore version 1" })
  ).not.toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: copy.contents.backToCurrent })
  ).toBeVisible();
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

test("a failed delete from the trash with an empty error message shows the fallback toast", async () => {
  const fetchMock = open(
    detail({
      user_permission: "OWNER",
      owner: { id: "user-me", email: "me@example.com" },
      can_delete: true,
    })
  );
  const error = jest.spyOn(toast, "error");
  const user = setupUser();

  await user.click(await screen.findByRole("button", { name: "Delete skill" }));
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

test("an installed skill whose current version has errors has the Has errors badge beside its title, no Problem row and no Uninstall", async () => {
  open(
    detail({
      user_permission: "VIEWER",
      owner: { id: "other", email: "other@example.com" },
      enabled: true,
      can_toggle: false,
      is_valid: false,
    })
  );

  const status = messages.customize.detail.status;
  const badge = within(
    await screen.findByLabelText("admin-page-title")
  ).getByText(status.invalid);
  expect(badge).toBeVisible();
  await setupUser().hover(badge);
  expect(await screen.findByRole("tooltip")).toHaveTextContent(
    "This skill's current version has errors. It does not run, and you cannot turn it on or off until its owner fixes it."
  );
  expect(screen.queryByText("Problem")).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: /^(Enable|Disable)$/ })
  ).not.toBeInTheDocument();
});

test("a required skill whose current version has errors shows Has errors, not Required, beside its title", async () => {
  open(
    detail({
      user_permission: "VIEWER",
      owner: { id: "other", email: "other@example.com" },
      enabled: true,
      can_toggle: false,
      required_for_user: true,
      is_valid: false,
    })
  );

  const title = await screen.findByLabelText("admin-page-title");
  expect(
    await within(title).findByText(messages.customize.detail.status.invalid)
  ).toBeVisible();
  expect(
    within(title).queryByText(messages.customize.catalog.state.required)
  ).not.toBeInTheDocument();
});

test("an editor who is not the owner sees the page of a skill whose version has errors, with Has errors", async () => {
  open(
    detail({
      user_permission: "EDITOR",
      owner: { id: "other", email: "other@example.com" },
      enabled: false,
      can_toggle: false,
      is_valid: false,
    })
  );

  expect(
    await screen.findByRole("tab", { name: copy.tabs.overview })
  ).toBeVisible();
  expect(
    within(screen.getByLabelText("admin-page-title")).getByText(
      messages.customize.detail.status.invalid
    )
  ).toBeVisible();
  expect(screen.queryByText(/is not available to you/)).not.toBeInTheDocument();
});

test("on Customize, a skill that a manager sees but was not given is not available", async () => {
  open(
    detail({
      user_permission: "VIEWER",
      owner: { id: "other", email: "other@example.com" },
      enabled: false,
      can_toggle: false,
      member_visible: false,
    })
  );

  expect(
    await screen.findByText(
      "This skill is not available to you, or it was removed."
    )
  ).toBeVisible();
  expect(screen.queryByText("Problem")).not.toBeInTheDocument();
});

test("the admin skill page manages a skill it cannot install, with no install state and no reason", async () => {
  open(
    detail({
      user_permission: "VIEWER",
      owner: { id: "other", email: "other@example.com" },
      enabled: false,
      can_toggle: false,
    }),
    "/admin/skills/custom-1",
    "admin"
  );

  expect(
    await screen.findByRole("tab", { name: copy.tabs.overview })
  ).toBeVisible();
  expect(screen.queryByText(/is not available to you/)).not.toBeInTheDocument();
  expect(screen.queryByText("Problem")).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: /^(Enable|Disable)$/ })
  ).not.toBeInTheDocument();
  expect(
    within(screen.getByLabelText("admin-page-title")).queryByText(
      messages.customize.detail.status.invalid
    )
  ).not.toBeInTheDocument();
});

test("the owner's header is the Edit gear, the trash, Share, the toggle, then More with Move to organization", async () => {
  const user = setupUser();
  const skill = detail({
    user_permission: "OWNER",
    owner: { id: "user-me", email: "me@example.com" },
    can_delete: true,
    enabled: true,
    public_permission: null,
    is_personal: true,
  });
  open(skill, undefined, undefined, { "/api/plugins/custom-1/share": skill });

  await screen.findByRole("button", {
    name: messages.customize.catalog.placement.actions.disable,
  });
  const more = messages.customize.catalog.state.menuLabel.replace(
    "{name}",
    "report-writer"
  );
  expect(headerActionNames()).toEqual([
    "Edit skill",
    "Delete skill",
    copy.share,
    messages.customize.catalog.placement.actions.disable,
    more,
  ]);
  const [, remove, share, toggle] = headerActions();
  expect(remove).toHaveAttribute("data-interactive-prominence", "tertiary");
  expect(remove).toHaveTextContent("");
  expect(share).toHaveAttribute("data-interactive-prominence", "secondary");
  // Uninstall is a plain secondary: no red.
  expect(toggle).toHaveAttribute("data-interactive-prominence", "secondary");
  expect(toggle).toHaveAttribute("data-interactive-variant", "default");

  // Move to organization opens main's share dialog ready to publish: its
  // title says so, and General access starts at the organization.
  await user.click(screen.getByRole("button", { name: more }));
  await user.click(
    screen.getByRole("menuitem", {
      name: messages.skills.modals.share.moveButton.label,
    })
  );
  const dialog = await screen.findByRole("dialog", {
    name: "Move report-writer to your organization",
  });
  expect(
    await within(dialog).findByText(
      messages.skills.modals.share.publishWarning.title
    )
  ).toBeVisible();
});

test("Request for organization opens the share dialog with the review note", async () => {
  const skill = detail({
    user_permission: "OWNER",
    owner: { id: "user-me", email: "me@example.com" },
    publish_action: "review",
    public_permission: null,
    is_personal: true,
  });
  open(skill, undefined, undefined, { "/api/plugins/custom-1/share": skill });
  const user = setupUser();
  const more = messages.customize.catalog.state.menuLabel.replace(
    "{name}",
    "report-writer"
  );
  await user.click(await screen.findByRole("button", { name: more }));
  await user.click(
    screen.getByRole("menuitem", {
      name: messages.skills.modals.share.requestButton.label,
    })
  );
  const dialog = await screen.findByRole("dialog", {
    name: "Request report-writer for your organization",
  });
  expect(
    await within(dialog).findByText(
      messages.skills.modals.share.publishWarning.reviewDescription
    )
  ).toBeVisible();
});

test("a skill in the organization's library has no More menu for its owner", async () => {
  open(
    detail({
      user_permission: "OWNER",
      owner: { id: "user-me", email: "me@example.com" },
      can_delete: true,
      enabled: true,
      marketplace: ORGANIZATION_LIBRARY,
    })
  );

  await screen.findByRole("button", {
    name: messages.customize.catalog.placement.actions.disable,
  });
  expect(
    screen.queryByRole("button", { name: /More/ })
  ).not.toBeInTheDocument();
});

test("a skill manager who cannot open the admin panel gets no gear", async () => {
  mockIsGlobalHolder = true;
  open(
    detail({
      user_permission: "OWNER",
      owner: { id: "user-me", email: "me@example.com" },
      can_delete: true,
    })
  );

  await screen.findByRole("button", { name: "Delete skill" });
  expect(
    screen.queryByRole("link", { name: "Manage in Admin" })
  ).not.toBeInTheDocument();
});

test("an admin's gear is Manage in Admin on an organization skill, to the admin skill page; the admin page has none", async () => {
  mockAdminCapabilities = ["admin"];
  const owner = {
    user_permission: "OWNER" as const,
    owner: { id: "user-me", email: "me@example.com" },
    can_delete: true,
    marketplace: ORGANIZATION_LIBRARY,
  };
  open(detail(owner));

  const gear = await screen.findByRole("link", { name: "Manage in Admin" });
  expect(gear).toHaveAttribute("href", "/admin/skills/custom-1");
  expect(headerActionNames()[0]).toBe("Manage in Admin");
  cleanup();

  open(detail(owner), "/admin/skills/custom-1", "admin");
  await screen.findByRole("button", { name: "Delete skill" });
  expect(
    screen.queryByRole("link", { name: "Manage in Admin" })
  ).not.toBeInTheDocument();
});

test("an admin's own private skill has the Edit gear, and a colleague's share has no gear", async () => {
  mockAdminCapabilities = ["admin"];
  open(
    detail({
      user_permission: "OWNER",
      owner: { id: "user-me", email: "me@example.com" },
    })
  );
  await setupUser().click(
    await screen.findByRole("button", { name: "Edit skill" })
  );
  expect(window.location.search).toBe("?edit=1");
  expect(
    screen.queryByRole("link", { name: "Manage in Admin" })
  ).not.toBeInTheDocument();
  cleanup();

  open(
    detail({
      user_permission: "VIEWER",
      owner: { id: "other", email: "other@example.com" },
    })
  );
  await screen.findByRole("heading", { name: "report-writer" });
  expect(
    screen.queryByRole("link", { name: "Manage in Admin" })
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Edit skill" })
  ).not.toBeInTheDocument();
});

test("a Can edit user gets the Edit gear but no trash, even when the server lets them delete", async () => {
  open(
    detail({
      user_permission: "EDITOR",
      owner: { id: "other", email: "other@example.com" },
      can_delete: true,
    })
  );
  expect(
    await screen.findByRole("button", { name: "Edit skill" })
  ).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "Delete skill" })
  ).not.toBeInTheDocument();
});

test("a viewer's header has only the toggle, Install as primary", async () => {
  open(
    detail({
      user_permission: "VIEWER",
      owner: { id: "other", email: "other@example.com" },
      enabled: false,
      can_delete: false,
    })
  );

  await screen.findByRole("button", {
    name: messages.customize.catalog.placement.actions.enable,
  });
  expect(headerActionNames()).toEqual([
    messages.customize.catalog.placement.actions.enable,
  ]);
  expect(headerActions()[0]).toHaveAttribute(
    "data-interactive-prominence",
    "primary"
  );
});

test("a skill the owner can delete and has not installed shows Install and the trash, never Uninstall", async () => {
  open(
    detail({
      user_permission: "OWNER",
      owner: { id: "user-me", email: "me@example.com" },
      can_delete: true,
      enabled: false,
    })
  );
  const user = setupUser();

  await screen.findByRole("button", {
    name: messages.customize.catalog.placement.actions.enable,
  });
  expect(
    screen.queryByRole("button", {
      name: messages.customize.catalog.placement.actions.disable,
    })
  ).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Delete skill" }));
  expect(await screen.findByRole("dialog")).toHaveTextContent("report-writer");
});

test("Uninstall on a skill the owner can delete only turns it off", async () => {
  const fetchMock = open(
    detail({
      user_permission: "OWNER",
      owner: { id: "user-me", email: "me@example.com" },
      can_delete: true,
      enabled: true,
    }),
    undefined,
    undefined,
    {
      "PUT /api/plugins/custom-1/enabled": {
        ...detail({ can_delete: true }),
        enabled: false,
      },
    }
  );
  const user = setupUser();

  await user.click(
    await screen.findByRole("button", {
      name: messages.customize.catalog.placement.actions.disable,
    })
  );

  await waitFor(() =>
    expect(
      requestBody(fetchMock, "PUT", "/api/plugins/custom-1/enabled")
    ).toEqual({ enabled: false })
  );
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  expect(
    fetchMock.mock.calls.some(([, init]) => init?.method === "DELETE")
  ).toBe(false);
});

test("keeps Uninstall pending until the server answers, then shows Install", async () => {
  const answer = deferred<unknown>();
  const skill = detail({
    user_permission: "OWNER",
    owner: { id: "user-me", email: "me@example.com" },
    enabled: true,
  });
  open(skill, undefined, undefined, {
    "PUT /api/plugins/custom-1/enabled": () => answer.promise,
  });
  const copy = {
    install: messages.customize.catalog.placement.actions.enable,
    uninstall: messages.customize.catalog.placement.actions.disable,
  };
  const user = setupUser();

  await user.click(await screen.findByRole("button", { name: copy.uninstall }));
  const uninstall = screen.getByRole("button", { name: copy.uninstall });
  expect(within(uninstall).getByRole("status")).toBeInTheDocument();
  expect(uninstall).toBeEnabled();

  answer.resolve({ ...skill, enabled: false });
  const install = await screen.findByRole("button", { name: copy.install });
  await waitFor(() =>
    expect(within(install).queryByRole("status")).not.toBeInTheDocument()
  );
});

describe("Install", () => {
  const installCopy = {
    install: messages.customize.catalog.placement.actions.enable,
    uninstall: messages.customize.catalog.placement.actions.disable,
  };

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

  test("keeps Install pending until the server answers, then shows Uninstall", async () => {
    const answer = deferred<unknown>();
    const { fetchMock, skill } = openInstallable(() => answer.promise);
    const user = setupUser();

    await user.click(
      await screen.findByRole("button", { name: installCopy.install })
    );
    const install = screen.getByRole("button", { name: installCopy.install });
    // In flight: the clicked label, the loader, the usual look, and no
    // second request.
    expect(within(install).getByRole("status")).toBeInTheDocument();
    expect(install).toBeEnabled();
    await user.click(install);

    answer.resolve({ ...skill, enabled: true });
    await waitFor(() =>
      expect(
        within(
          screen.getByRole("button", { name: installCopy.uninstall })
        ).queryByRole("status")
      ).not.toBeInTheDocument()
    );
    expect(
      fetchMock.mock.calls.filter(([, init]) => init?.method === "PUT")
    ).toHaveLength(1);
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

test.each([
  ["/app/customize/skills/custom-1", undefined],
  ["/admin/skills/custom-1", "admin" as const],
])(
  "the Overview at %s has the integration page's cards: the description and the facts",
  async (url, from) => {
    open(
      detail({
        user_permission: "OWNER",
        owner: { id: "user-me", email: "me@example.com" },
      }),
      url,
      from
    );

    const description = await screen.findByRole("region", {
      name: messages.customize.detail.description,
    });
    expect(
      within(description).getByText("Draft a structured report from notes.")
    ).toBeVisible();
    expect(
      screen.getByRole("region", {
        name: messages.admin.integrations.detail.overview.facts,
      })
    ).toBeVisible();
  }
);

test("a viewer's Contents has Download and a read-only picker of the versions up to the one they run", async () => {
  const runs = {
    created_by_email: "me@example.com",
    review_status: "published",
    manifest_version: null,
  };
  open(
    detail({ user_permission: "VIEWER", owner: { id: "o", email: "o@x.io" } }),
    "/app/customize/skills/custom-1?tab=contents",
    undefined,
    {
      "/api/plugins/custom-1/versions": [
        {
          ...runs,
          id: "version-2",
          version_number: 2,
          created_at: "2026-11-01T10:00:00Z",
          is_current: true,
          user_runs: true,
        },
        {
          ...runs,
          id: "version-1",
          version_number: 1,
          created_at: "2026-10-01T10:00:00Z",
          is_current: false,
          user_runs: false,
        },
      ],
      "/api/plugins/custom-1/versions/version-2": {
        description: "The second description",
        instructions_markdown: "# Report writer\n\nThe second instructions.",
        files: [{ path: "references/v2.md", size: 10 }],
        plugin: null,
      },
    }
  );
  const user = setupUser();
  expect(
    await screen.findByRole("button", { name: copy.contents.download })
  ).toBeVisible();
  // The body and files are the version the picker and Download name, read
  // by its ID, not the running preview.
  expect(screen.getByText(/The second instructions/)).toBeVisible();
  expect(screen.getByRole("treeitem", { name: "v2.md" })).toBeVisible();
  expect(screen.queryByText(/Write the report/)).not.toBeInTheDocument();
  await user.click(
    screen.getByRole("button", { name: copy.contents.versionPicker })
  );
  await user.click(screen.getByRole("option", { name: /^v1/ }));
  expect(window.location.search).toBe("?tab=contents&version=version-1");
  expect(await screen.findByText(/The first instructions/)).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "Restore version 1" })
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: copy.contents.edit })
  ).not.toBeInTheDocument();
});

test("an admin's published organization skill has no trash in Customize; a Personal skill does", async () => {
  mockAdminCapabilities = ["admin"];
  open(
    detail({
      user_permission: "OWNER",
      owner: { id: "user-me", email: "me@example.com" },
      can_delete: true,
      marketplace: ORGANIZATION_LIBRARY,
    })
  );
  await screen.findByRole("link", { name: "Manage in Admin" });
  expect(
    screen.queryByRole("button", { name: "Delete skill" })
  ).not.toBeInTheDocument();
  cleanup();

  open(
    detail({
      user_permission: "OWNER",
      owner: { id: "user-me", email: "me@example.com" },
      can_delete: true,
    })
  );
  expect(
    await screen.findByRole("button", { name: "Delete skill" })
  ).toBeVisible();
});
