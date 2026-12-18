import { FetchError } from "@/lib/fetcher";
import {
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import SkillVersionsTab from "@/sections/modals/skills/SkillVersionsTab";
import type { SkillVersion } from "@/lib/skills/types";
import { customFixture } from "@/lib/skills/__fixtures__/picker";
import messages from "@/i18n/messages/en.json";

const mockFetch = jest.fn();
const mockRestoreSkillVersion = jest.fn();
const mockPublishSkill = jest.fn();
const mockToast = {
  success: jest.fn(),
  info: jest.fn(),
  warning: jest.fn(),
  error: jest.fn(),
};

jest.mock("@/lib/fetcher", () => ({
  ...jest.requireActual("@/lib/fetcher"),
  errorHandlingFetcher: (...args: unknown[]) => mockFetch(...args),
}));

jest.mock("@/lib/skills/api", () => ({
  ...jest.requireActual("@/lib/skills/api"),
  restorePluginVersion: (...args: unknown[]) =>
    mockRestoreSkillVersion(...args),
  publishPlugin: (...args: unknown[]) => mockPublishSkill(...args),
}));

jest.mock("@opal/layouts", () => ({
  ...jest.requireActual("@opal/layouts"),
  toast: {
    success: (...args: unknown[]) => mockToast.success(...args),
    info: (...args: unknown[]) => mockToast.info(...args),
    warning: (...args: unknown[]) => mockToast.warning(...args),
    error: (...args: unknown[]) => mockToast.error(...args),
  },
}));

function version(overrides: Partial<SkillVersion> = {}): SkillVersion {
  return {
    id: "version-1",
    version_number: 1,
    created_at: "2026-11-01T10:00:00Z",
    created_by_email: "owner@example.com",
    is_current: false,
    review_status: "draft",
    manifest_version: null,
    ...overrides,
  };
}

const VERSIONS: SkillVersion[] = [
  version({ id: "version-3", version_number: 3, is_current: true }),
  version({ id: "version-2", version_number: 2 }),
  version({ id: "version-1", version_number: 1 }),
];

const SKILL = customFixture({
  id: "skill-1",
  user_permission: "OWNER",
  current_version_id: "version-3",
  current_version_number: 3,
});

function renderTab(
  overrides: Partial<Parameters<typeof SkillVersionsTab>[0]> = {}
) {
  return render(
    <SkillVersionsTab
      skill={SKILL}
      canPublish
      onChanged={jest.fn()}
      {...overrides}
    />
  );
}

function staleError(): Error {
  return new FetchError("stale", 409, {
    error_code: "PLUGIN_VERSION_STALE",
  });
}

describe("SkillVersionsTab", () => {
  beforeEach(() => {
    mockFetch.mockReset().mockImplementation(async (url: string) => {
      if (url === "/api/plugins/skill-1/versions") return VERSIONS;
      if (url === "/api/plugins/skill-1/versions/version-2") {
        return {
          description: "Older description",
          instructions_markdown: "Older instructions.",
        };
      }
      throw new Error(`unexpected ${url}`);
    });
    mockRestoreSkillVersion.mockReset();
    mockPublishSkill.mockReset();
    Object.values(mockToast).forEach((fn) => fn.mockReset());
  });

  it("shows more than ten versions ten to a page", async () => {
    const user = setupUser();
    const many = Array.from({ length: 12 }, (_, index) =>
      version({
        id: `version-${12 - index}`,
        version_number: 12 - index,
        is_current: index === 0,
      })
    );
    mockFetch.mockImplementation(async () => many);
    renderTab();

    expect(await screen.findByText("v12")).toBeVisible();
    expect(screen.getByText("v3")).toBeVisible();
    expect(screen.queryByText("v2")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Next page" }));
    expect(screen.getByText("v2")).toBeVisible();
    expect(screen.getByText("v1")).toBeVisible();
    expect(screen.queryByText("v12")).not.toBeInTheDocument();
  });

  it("a version's menu offers View files and Download ZIP, and an older version compares with the current one", async () => {
    const user = setupUser();
    mockFetch.mockImplementation(async (url: string) => {
      const answers: Record<string, unknown> = {
        "/api/plugins/skill-1/versions": VERSIONS,
        "/api/plugins/skill-1/versions/version-2": {
          description: "Older description",
          instructions_markdown: "Older instructions.",
          files: [{ path: "notes.md", size: 12 }],
          plugin: null,
        },
        "/api/plugins/skill-1/versions/version-2/changes?base_version_id=version-3":
          [{ path: "notes.md", status: "modified", size: 12 }],
        "/api/plugins/skill-1/versions/version-2/file?path=SKILL.md": {
          text: "Older instructions.",
          published_text: null,
        },
        "/api/plugins/skill-1/versions/version-2/file?path=notes.md": {
          text: "Older note.\n",
          published_text: null,
        },
        "/api/plugins/skill-1/versions/version-3/file?path=notes.md": {
          text: "Current note.\n",
          published_text: null,
        },
      };
      if (url in answers) return answers[url];
      throw new Error(`unexpected ${url}`);
    });
    renderTab();
    await screen.findByText("v3");

    // The current version has nothing to compare with.
    await user.click(
      screen.getByRole("button", { name: "More for version 3" })
    );
    expect(
      screen.getAllByRole("menuitem").map((item) => item.textContent)
    ).toEqual(["View files", "Download ZIP"]);
    await user.keyboard("{Escape}");

    await user.click(
      screen.getByRole("button", { name: "More for version 2" })
    );
    await user.click(
      screen.getByRole("menuitem", { name: "Compare with current" })
    );

    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveAccessibleName(/^v2 compared with v3 \(current\)/);
    expect(
      await within(dialog).findByRole("treeitem", { name: /notes\.md/ })
    ).toHaveTextContent("Modified");

    // The comparison opens on the modified file, on its diff from the same
    // file in the current version.
    expect(await within(dialog).findByText("Older note.")).toBeVisible();
    expect(within(dialog).getByText("Current note.")).toBeVisible();

    await user.click(within(dialog).getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("lists versions with their author and offers Restore for every older version", async () => {
    renderTab();

    expect(await screen.findByText("v3")).toBeVisible();
    expect(screen.getByText("Current")).toBeVisible();
    expect(screen.getAllByText(/owner@example\.com/)).toHaveLength(3);
    expect(
      screen.getByRole("button", { name: "Restore version 2" })
    ).toBeVisible();
    expect(
      screen.queryByRole("button", { name: "Restore version 3" })
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Restore version 1" })
    ).toBeVisible();
  });

  it("keeps Upload New Version when the version history fails to load", async () => {
    const user = setupUser();
    const onUpload = jest.fn();
    mockFetch.mockRejectedValue(new Error("history failed"));
    renderTab({ onUpload });

    expect(
      await screen.findByText(messages.skills.modals.versions.loadError.title)
    ).toBeVisible();
    await user.click(
      screen.getByRole("button", {
        name: messages.plugins.member.detail.actions.uploadVersion,
      })
    );
    expect(onUpload).toHaveBeenCalledTimes(1);
  });

  it("shows the stale-version message when another save came first", async () => {
    const user = setupUser();
    mockRestoreSkillVersion.mockRejectedValue(staleError());
    renderTab();

    await user.click(
      await screen.findByRole("button", { name: "Restore version 2" })
    );

    expect(
      await screen.findByText("This skill changed since you opened it")
    ).toBeVisible();
    expect(
      screen.getByRole("button", { name: "Restore version 2" })
    ).toBeDisabled();
    expect(mockToast.error).not.toHaveBeenCalled();
  });

  it("shows the version, its plugin.json version, the author and the save time in columns, and no preview", async () => {
    mockFetch.mockImplementation(async (url: string) => {
      if (url === "/api/plugins/skill-1/versions")
        return [
          version({
            id: "v2",
            version_number: 2,
            is_current: true,
            created_by_email: null,
          }),
          version({ id: "v1", version_number: 1, manifest_version: "1.0.0" }),
        ];
      throw new Error(`unexpected ${url}`);
    });
    renderTab({ skill: { ...SKILL, current_version_id: "v2" } });

    const table = await screen.findByRole("table", { name: "Versions" });
    const [head, ...rows] = within(table).getAllByRole("row");
    if (!head) throw new Error("No header row");
    expect(
      within(head)
        .getAllByRole("columnheader")
        .map((header) => header.textContent)
    ).toEqual(["Version", "Version in plugin.json", "Author", "Saved", ""]);
    const cells = rows.map((row) =>
      within(row)
        .getAllByRole("cell")
        .map((cell) => cell.textContent)
    );
    // The save time is in the zone of the machine, so only its year is sure.
    expect(cells).toEqual([
      ["v2Current", "", "Unknown", expect.stringContaining("2026"), ""],
      [
        "v1",
        "1.0.0",
        "owner@example.com",
        expect.stringContaining("2026"),
        "Restore",
      ],
    ]);
    expect(
      screen.queryByRole("button", { name: /^Preview version/ })
    ).not.toBeInTheDocument();
  });

  it("shows the current, in-review and published states as badges on the version", async () => {
    mockFetch.mockResolvedValue([
      version({ id: "v4", version_number: 4, is_current: true }),
      version({ id: "v3", version_number: 3, review_status: "pending" }),
      version({ id: "v2", version_number: 2 }),
      version({ id: "v1", version_number: 1, review_status: "published" }),
    ]);
    renderTab({ skill: { ...SKILL, current_version_id: "v4" } });

    expect(await screen.findByText("Pending review")).toBeVisible();
    expect(screen.getByText("Published")).toBeVisible();
    expect(screen.getByText("Current")).toBeVisible();
    expect(screen.queryByText("Draft")).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Restore version 2" })
    ).toBeVisible();
  });

  it("shows the version an admin did not approve, with the reason", async () => {
    mockFetch.mockResolvedValue([
      version({
        id: "version-3",
        version_number: 3,
        is_current: true,
        review_status: "denied",
      }),
    ]);
    renderTab({
      skill: {
        ...SKILL,
        published_version_number: 2,
        denied_review: { version_number: 3, reason: "Remove the API key." },
      },
    });

    expect(await screen.findByText("Not approved")).toBeVisible();
    expect(
      screen.getByText("Version 3 was not approved: Remove the API key.")
    ).toBeVisible();
  });

  it("shows no Publish update button to an editor", async () => {
    renderTab({
      skill: {
        ...SKILL,
        user_permission: "EDITOR",
        published_version_number: 2,
      },
      canPublish: false,
    });

    await screen.findByText("v3");
    expect(
      screen.queryByRole("button", { name: "Publish update" })
    ).not.toBeInTheDocument();
  });

  it("explains that publishing is off instead of offering Publish update", async () => {
    const { unmount } = renderTab({
      skill: { ...SKILL, published_version_number: 2, publish_action: "off" },
    });

    expect(
      await screen.findByText(
        "Publishing is turned off. Ask an admin to publish this update."
      )
    ).toBeVisible();
    expect(
      screen.queryByRole("button", { name: "Publish update" })
    ).not.toBeInTheDocument();
    unmount();

    renderTab({
      skill: {
        ...SKILL,
        published_version_number: 2,
        publish_action: "publish",
      },
    });
    const button = await screen.findByRole("button", {
      name: "Publish update",
    });
    expect(button).toBeVisible();
    expect(button.closest("tr")).toHaveTextContent("v3");
  });

  it("hides the button while the current version is pending", async () => {
    mockFetch.mockResolvedValue([
      version({
        id: "version-3",
        version_number: 3,
        is_current: true,
        review_status: "pending",
      }),
    ]);
    renderTab({
      skill: {
        ...SKILL,
        published_version_number: 2,
        pending_version_number: 3,
      },
    });

    expect(await screen.findByText("Pending review")).toBeVisible();
    expect(
      screen.queryByRole("button", { name: "Publish update" })
    ).not.toBeInTheDocument();
  });

  it("says so when a publish leaves the version neither published nor in review", async () => {
    const user = setupUser();
    // An admin denied the request before the answer came.
    mockPublishSkill.mockResolvedValue({
      ...SKILL,
      published_version_number: 2,
      pending_version_number: null,
    });
    renderTab({ skill: { ...SKILL, published_version_number: 2 } });

    await user.click(
      await screen.findByRole("button", { name: "Publish update" })
    );

    await waitFor(() =>
      expect(mockToast.warning).toHaveBeenCalledWith(
        "Version 3 was not published. Check the state of the version."
      )
    );
    expect(mockToast.success).not.toHaveBeenCalled();
  });

  it("offers Publish update for a version saved after the pending one", async () => {
    const user = setupUser();
    mockPublishSkill.mockResolvedValue({
      ...SKILL,
      published_version_number: 1,
      pending_version_number: 3,
    });
    renderTab({
      skill: {
        ...SKILL,
        published_version_number: 1,
        pending_version_number: 2,
      },
    });

    await user.click(
      await screen.findByRole("button", { name: "Publish update" })
    );

    await waitFor(() =>
      expect(mockPublishSkill).toHaveBeenCalledWith("skill-1", "version-3")
    );
  });
});
