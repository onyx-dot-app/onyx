import {
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import SkillsPage from "@/views/SkillsPage";
import { SWR_KEYS } from "@/lib/swr-keys";
import { mockFetch } from "@tests/setup/integrationTestUtils";
import type { CustomSkill, SkillsList } from "@/lib/skills/types";

const mockBulkUpdateSkills = jest.fn();
const mockRefresh = jest.fn();
const mockMutate = jest.fn();
const mockToastError = jest.fn();
const mockRouterReplace = jest.fn();
const mockUseUserSkills = jest.fn();
const mockStageSkillCreationDraft = jest.fn();

jest.mock("swr", () => ({
  __esModule: true,
  ...jest.requireActual("swr"),
  useSWRConfig: () => ({ mutate: mockMutate, cache: new Map() }),
}));

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  useRouter: () => ({ replace: mockRouterReplace }),
  usePathname: () => "/admin/skills",
  useSearchParams: () => new URLSearchParams(window.location.search),
  useParams: () => mockParams,
}));

let mockParams: { id?: string } = {};

jest.mock("@/sections/customize/CustomizeSkillPage", () => ({
  __esModule: true,
  default: ({ skillId }: { skillId: string }) => <p>Skill page {skillId}</p>,
}));

jest.mock("@/hooks/useUserSkills", () => ({
  __esModule: true,
  default: (...args: unknown[]) => mockUseUserSkills(...args),
}));

jest.mock("@/lib/skills/api", () => ({
  ...jest.requireActual("@/lib/skills/api"),
  bulkUpdateSkills: (...args: unknown[]) => mockBulkUpdateSkills(...args),
}));

jest.mock("@opal/layouts/toast/store", () => ({
  toast: {
    error: (...args: unknown[]) => mockToastError(...args),
    success: jest.fn(),
  },
}));

jest.mock("@/lib/skills/creationDraft", () => ({
  stageSkillCreationDraft: (...args: unknown[]) =>
    mockStageSkillCreationDraft(...args),
}));

let mockIsManager = false;
jest.mock("@/lib/permissions/hooks", () => ({
  usePermissionAuthority: () => ({
    isGlobalHolder: mockIsManager,
    isScopedManager: false,
  }),
}));

jest.mock("@/sections/skills/SkillReviewRequests", () => ({
  __esModule: true,
  default: () => <div>Publish requests list</div>,
}));

jest.mock("@/sections/skills/SkillLimitUsersBanner", () => ({
  __esModule: true,
  default: () => null,
}));

function customSkill(id: string, name: string): CustomSkill {
  return {
    source: "custom",
    id,
    name,
    description: `${name} description`,
    is_available: null,
    unavailable_reason: null,
    is_valid: true,
    is_personal: false,
    enabled: false,
    can_toggle: true,
    installation_policy: "AVAILABLE",
    default_installation_policy: "AVAILABLE",
    can_delete: true,
    group_summaries: [],
    required_for_user: false,
    author_user_id: "owner-id",
    author_email: "owner@example.com",
    owner: { id: "owner-id", email: "owner@example.com" },
    ownership_vacant: false,
    created_at: null,
    updated_at: null,
    user_shares: [],
    group_shares: [],
    public_permission: "VIEWER",
    // The backend gives an organization-wide skill manager edit access.
    user_permission: "EDITOR",
    member_visible: true,
    current_version_id: null,
    current_version_number: null,
    published_version_number: null,
    pending_version_number: null,
    denied_review: null,
    publish_action: "publish",
    kind: "skill",
    available_count: 0,
    needed_count: 0,
    integration_ids: [],
    plugin: null,
    marketplace: null,
    content_locked: false,
  };
}

function builtinSkill(): SkillsList["builtins"][number] {
  return {
    ...customSkill("builtin-browser", "Browser"),
    source: "builtin",
    can_toggle: false,
    is_available: true,
    is_personal: false,
  };
}

describe("admin SkillsPage", () => {
  let skillsData: SkillsList;
  let fetchMock: jest.SpyInstance;

  afterEach(() => {
    fetchMock.mockRestore();
    window.history.replaceState(null, "", "/");
    mockParams = {};
  });

  beforeEach(() => {
    fetchMock = mockFetch({ [SWR_KEYS.shareableUsers(true)]: [] });
    mockIsManager = false;
    skillsData = {
      publish_action: "publish",
      builtins: [],
      customs: [
        customSkill("first-id", "first-skill"),
        customSkill("second-id", "second-skill"),
      ],
    };
    mockUseUserSkills.mockImplementation(() => ({
      data: skillsData,
      error: undefined,
      isLoading: false,
      refresh: mockRefresh,
    }));
    mockRefresh.mockImplementation(async (updater?: unknown) => {
      if (typeof updater === "function") {
        skillsData = updater(skillsData);
      }
      return skillsData;
    });
    mockMutate.mockReset();
    mockBulkUpdateSkills.mockReset();
    mockRouterReplace.mockReset();
    window.history.replaceState(null, "", "/");
    mockStageSkillCreationDraft.mockReset();
    mockStageSkillCreationDraft.mockReturnValue("draft-id");
  });

  it("a manager opens the shared Policy page from the header, and the settings card is no longer at the bottom", async () => {
    mockIsManager = true;
    render(<SkillsPage />);
    expect(
      screen.queryByText("Skill publishing settings")
    ).not.toBeInTheDocument();
    await setupUser().click(screen.getByRole("button", { name: "Policy" }));
    await waitFor(() =>
      expect(window.location.pathname + window.location.search).toBe(
        "/admin/plugins?policy="
      )
    );
  });

  it("a member gets no Policy button", () => {
    render(<SkillsPage />);
    expect(
      screen.queryByRole("button", { name: "Policy" })
    ).not.toBeInTheDocument();
  });

  it("opens a custom skill on its skill page", async () => {
    skillsData.customs = [
      {
        ...customSkill("shared-id", "shared-skill"),
        user_permission: "VIEWER",
        member_visible: true,
      },
    ];
    render(<SkillsPage />);
    const user = setupUser();
    await user.click(screen.getByRole("row", { name: "Open shared-skill" }));
    await waitFor(() =>
      expect(window.location.pathname).toBe("/admin/skills/shared-id")
    );
  });

  it("lists each skill of a plugin from its plugin, and opens it on the plugin's page", async () => {
    skillsData.customs = [
      {
        ...customSkill("kit-id", "agent-teams"),
        kind: "plugin",
        plugin: {
          manifest: null,
          needs: [],
          hooks: [],
          skills: [
            {
              path: "skills/review",
              name: "review-patterns",
              description: "Review code.",
            },
          ],
        },
      },
    ];
    render(<SkillsPage />);
    const row = screen.getByRole("row", { name: "Open review-patterns" });
    expect(
      within(row).getByText("from agent-teams · Review code.")
    ).toBeInTheDocument();
    // Its plugin's page shares and uninstalls it, so it cannot be selected.
    expect(within(row).getByRole("checkbox")).toHaveAttribute(
      "aria-disabled",
      "true"
    );

    await setupUser().click(row);
    await waitFor(() =>
      expect(window.location.pathname + window.location.search).toBe(
        "/admin/plugins/kit-id?skill=skills%2Freview"
      )
    );
  });

  it("matches a plugin's skill by its plugin, not by its sibling skills", async () => {
    skillsData.customs = [
      {
        ...customSkill("kit-id", "agent-teams"),
        kind: "plugin",
        plugin: {
          manifest: null,
          needs: [],
          hooks: [],
          skills: [
            { path: "skills/plan", name: "plan", description: "Plan work." },
            {
              path: "skills/review",
              name: "review",
              description: "Review code.",
            },
          ],
        },
      },
    ];
    render(<SkillsPage />);
    const user = setupUser();
    const search = screen.getByPlaceholderText("Search skills...");

    await user.type(search, "review");
    expect(screen.getByRole("row", { name: "Open review" })).toBeVisible();
    expect(screen.queryByRole("row", { name: "Open plan" })).toBeNull();

    await user.clear(search);
    await user.type(search, "agent-teams");
    expect(screen.getByRole("row", { name: "Open review" })).toBeVisible();
    expect(screen.getByRole("row", { name: "Open plan" })).toBeVisible();
  });

  it("says why a plugin's skill or a skill the user cannot edit cannot be selected", async () => {
    skillsData.customs = [
      {
        ...customSkill("kit-id", "agent-teams"),
        kind: "plugin",
        plugin: {
          manifest: null,
          needs: [],
          hooks: [],
          skills: [
            {
              path: "skills/review",
              name: "review-patterns",
              description: "Review code.",
            },
          ],
        },
      },
      {
        ...customSkill("viewed-id", "viewed-skill"),
        user_permission: "VIEWER",
      },
      customSkill("edited-id", "edited-skill"),
    ];
    render(<SkillsPage />);
    const user = setupUser();

    const pluginSkill = screen.getByRole("checkbox", {
      name: "Select review-patterns",
    });
    expect(pluginSkill).toHaveAttribute("aria-disabled", "true");
    expect(pluginSkill).toHaveAccessibleDescription(
      "Part of the agent-teams plugin. Select the plugin on the Plugins page."
    );
    const viewed = screen.getByRole("checkbox", {
      name: "Select viewed-skill",
    });
    expect(viewed).toHaveAttribute("aria-disabled", "true");
    expect(viewed).toHaveAccessibleDescription(
      "You can only change skills you own or can edit."
    );
    expect(
      screen.getByRole("checkbox", { name: "Select edited-skill" })
    ).not.toHaveAttribute("aria-disabled");

    await user.hover(viewed);
    expect(await screen.findByRole("tooltip")).toHaveTextContent(
      "You can only change skills you own or can edit."
    );
  });

  it("wires in the admin table's source filter", async () => {
    skillsData.customs = [
      {
        ...customSkill("library-id", "library-skill"),
        marketplace: {
          id: "library",
          name: "Organization library",
          kind: "organization_library",
          repository: null,
          personal: false,
        },
      },
      customSkill("upload-id", "upload-skill"),
    ];
    render(<SkillsPage />);
    const user = setupUser();

    const source = screen.getByRole("combobox", {
      name: "Filter by marketplace",
    });
    expect(source).toHaveValue("All marketplaces");
    await user.click(source);
    await user.click(
      screen.getByRole("option", { name: /^Organization library/ })
    );
    // The filter keeps its name after a pick.
    expect(
      screen.getByRole("combobox", { name: "Filter by marketplace" })
    ).toHaveValue("Organization library");
    expect(
      screen.getByRole("row", { name: "Open library-skill" })
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("row", { name: "Open upload-skill" })
    ).not.toBeInTheDocument();
  });

  it("keeps the source and group filters after a skill's page shows", async () => {
    const sales = {
      group_id: 4,
      group_name: "Sales",
      permission: null,
      installation_policy: "AVAILABLE" as const,
    };
    const library = {
      id: "library",
      name: "Organization library",
      kind: "organization_library" as const,
      repository: null,
      personal: false,
    };
    skillsData.customs = [
      {
        ...customSkill("sales-id", "sales-skill"),
        marketplace: library,
        group_summaries: [sales],
      },
      { ...customSkill("library-id", "library-skill"), marketplace: library },
      { ...customSkill("upload-id", "upload-skill"), group_summaries: [sales] },
    ];
    const { rerender } = render(<SkillsPage />);
    const user = setupUser();
    await user.click(
      screen.getByRole("combobox", { name: "Filter by marketplace" })
    );
    await user.click(
      screen.getByRole("option", { name: /^Organization library/ })
    );
    await user.click(screen.getByRole("combobox", { name: "Filter by group" }));
    await user.click(screen.getByRole("option", { name: "Sales" }));

    mockParams = { id: "sales-id" };
    rerender(<SkillsPage />);
    expect(screen.getByText("Skill page sales-id")).toBeInTheDocument();
    mockParams = {};
    rerender(<SkillsPage />);

    expect(
      screen.getByRole("combobox", { name: "Filter by marketplace" })
    ).toHaveValue("Organization library");
    expect(
      screen.getByRole("combobox", { name: "Filter by group" })
    ).toHaveValue("Sales");
    expect(
      screen.getByRole("row", { name: "Open sales-skill" })
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("row", { name: "Open library-skill" })
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("row", { name: "Open upload-skill" })
    ).not.toBeInTheDocument();
  });

  it("leaves plugins out: they have their own admin page", () => {
    skillsData.customs = [
      customSkill("skill-id", "notes"),
      { ...customSkill("plugin-id", "review-kit"), kind: "plugin" },
    ];
    render(<SkillsPage />);
    expect(screen.getByRole("row", { name: "Open notes" })).toBeInTheDocument();
    expect(
      screen.queryByRole("row", { name: "Open review-kit" })
    ).not.toBeInTheDocument();
  });

  it("shows publish requests in the library to a non-admin skill manager", () => {
    mockIsManager = true;
    render(<SkillsPage />);
    expect(screen.getByText("Publish requests list")).toBeInTheDocument();
  });

  it("hides publish requests from a user who does not manage skills", () => {
    render(<SkillsPage />);
    expect(screen.queryByText("Publish requests list")).not.toBeInTheDocument();
  });

  it("lists the built-in skills on the admin page, also with no custom skill", () => {
    skillsData.builtins = [builtinSkill()];
    skillsData.customs = [];
    render(<SkillsPage />);
    expect(screen.getByRole("row", { name: "Open Browser" })).toBeVisible();
    expect(screen.queryByText("No custom skills yet")).not.toBeInTheDocument();
  });

  it("shows a built-in by its shown name, and finds it by that name", async () => {
    skillsData.builtins = [{ ...builtinSkill(), name: "pptx" }];
    render(<SkillsPage />);
    expect(
      screen.getByRole("row", { name: "Open Presentations" })
    ).toBeVisible();
    await setupUser().type(screen.getByRole("searchbox"), "Presentations");
    expect(
      screen.getByRole("row", { name: "Open Presentations" })
    ).toBeVisible();
  });

  it("shows the hosted-page built-in as Hosted pages", () => {
    skillsData.builtins = [{ ...builtinSkill(), name: "hosted-page" }];
    render(<SkillsPage />);
    expect(
      screen.getByRole("row", { name: "Open Hosted pages" })
    ).toBeVisible();
  });

  it("shows the empty state with no skill at all", () => {
    skillsData.builtins = [];
    skillsData.customs = [];
    render(<SkillsPage />);
    expect(screen.getByText("No custom skills yet")).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Start from scratch" })
    ).toBeInTheDocument();
  });

  it("shows the same description as the Customize tab", () => {
    render(<SkillsPage />);
    expect(
      screen.getByText(
        "Instructions that teach the assistant how to do a specific task."
      )
    ).toBeInTheDocument();
  });

  it("shows the selection count and bulk actions until the selection clears", async () => {
    render(<SkillsPage />);
    const user = setupUser();
    expect(screen.queryByText(/^\d+ selected$/)).not.toBeInTheDocument();
    await user.click(
      screen.getByRole("checkbox", { name: "Select first-skill" })
    );
    expect(screen.getByText("1 selected")).toBeInTheDocument();
    await user.click(
      screen.getByRole("checkbox", { name: "Select second-skill" })
    );
    expect(screen.getByText("2 selected")).toBeInTheDocument();
    await user.click(screen.getByRole("checkbox", { name: "Select all" }));
    expect(screen.queryByText(/^\d+ selected$/)).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "More actions" })
    ).not.toBeInTheDocument();
  });

  it("drops a staged bulk share when the selection changes", async () => {
    skillsData.customs = skillsData.customs.map((skill) => ({
      ...skill,
      public_permission: null,
      user_permission: "OWNER" as const,
    }));
    render(<SkillsPage />);
    const user = setupUser();
    await user.click(
      screen.getByRole("checkbox", { name: "Select first-skill" })
    );
    await user.click(screen.getByRole("button", { name: "More actions" }));
    await user.click(screen.getByRole("menuitem", { name: "Edit sharing" }));
    await user.click(
      screen.getByRole("radio", { name: "Everyone in the organization" })
    );
    await user.click(screen.getByRole("button", { name: "Close" }));
    await user.click(
      screen.getByRole("checkbox", { name: "Select second-skill" })
    );
    await user.click(screen.getByRole("button", { name: "More actions" }));
    await user.click(screen.getByRole("menuitem", { name: "Edit sharing" }));
    expect(
      await screen.findByRole("button", { name: "Apply to 2 skills" })
    ).toBeDisabled();
  });

  it("lists exactly the skills selected for deletion before confirming", async () => {
    const names = [
      "first-skill",
      "second-skill",
      "third-skill",
      "unselected-skill",
    ];
    skillsData.customs = names.map((name, index) => ({
      ...customSkill(`skill-${index}`, name),
      public_permission: null,
      user_permission: "OWNER",
      member_visible: true,
    }));
    render(<SkillsPage />);
    const user = setupUser();
    for (const name of names.slice(0, 3)) {
      await user.click(
        screen.getByRole("checkbox", { name: `Select ${name}` })
      );
    }
    await user.click(screen.getByRole("button", { name: "More actions" }));
    await user.click(screen.getByRole("menuitem", { name: "Delete" }));
    const dialog = screen.getByRole("dialog");
    const list = within(dialog).getByRole("list");
    expect(within(list).getAllByRole("listitem")).toHaveLength(3);
    for (const name of names.slice(0, 3))
      expect(within(list).getByText(name)).toBeVisible();
    expect(
      within(list).queryByText("unselected-skill")
    ).not.toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(mockBulkUpdateSkills).not.toHaveBeenCalled();
  });

  it("does not offer bulk delete when the server refuses one skill", async () => {
    skillsData.customs = [
      { ...customSkill("private", "private-skill"), public_permission: null },
      { ...customSkill("published", "published-skill"), can_delete: false },
    ].map((skill) => ({ ...skill, user_permission: "OWNER" as const }));
    render(<SkillsPage />);
    const user = setupUser();
    for (const name of ["private-skill", "published-skill"]) {
      await user.click(
        screen.getByRole("checkbox", { name: `Select ${name}` })
      );
    }
    await user.click(screen.getByRole("button", { name: "More actions" }));
    expect(screen.getByRole("menuitem", { name: "Delete" })).toHaveAttribute(
      "aria-disabled",
      "true"
    );
  });

  it("a search keeps only the selected skills that stay visible", async () => {
    render(<SkillsPage />);
    const user = setupUser();
    await user.click(screen.getByRole("checkbox", { name: "Select all" }));
    const search = screen.getByPlaceholderText("Search skills...");
    await user.type(search, "first");
    expect(screen.getByText("1 selected")).toBeInTheDocument();
    // A hidden skill does not come back selected.
    await user.clear(search);
    expect(screen.getByText("1 selected")).toBeInTheDocument();
    expect(mockBulkUpdateSkills).not.toHaveBeenCalled();
  });

  it("finds skills by owner email and by group name", async () => {
    skillsData.customs = [
      {
        ...customSkill("first-id", "first-skill"),
        owner: { id: "ana-id", email: "ana@example.com" },
      },
      {
        ...customSkill("second-id", "second-skill"),
        group_summaries: [
          {
            group_id: 3,
            group_name: "Design",
            permission: "VIEWER",
            installation_policy: null,
          },
        ],
      },
    ];
    render(<SkillsPage />);
    const user = setupUser();
    const search = screen.getByPlaceholderText("Search skills...");

    await user.type(search, "ana@");
    expect(screen.getByText("first-skill")).toBeInTheDocument();
    expect(screen.queryByText("second-skill")).not.toBeInTheDocument();

    await user.clear(search);
    await user.type(search, "design");
    expect(screen.getByText("second-skill")).toBeInTheDocument();
    expect(screen.queryByText("first-skill")).not.toBeInTheDocument();

    // Each word can match a different field.
    await user.clear(search);
    await user.type(search, "first ana");
    expect(screen.getByText("first-skill")).toBeInTheDocument();
    expect(screen.queryByText("second-skill")).not.toBeInTheDocument();
  });

  it("filters the list by a group of the visible group summaries", async () => {
    skillsData.customs = [
      {
        ...customSkill("first-id", "first-skill"),
        group_summaries: [
          {
            group_id: 3,
            group_name: "Design",
            permission: "VIEWER",
            installation_policy: "REQUIRED",
          },
        ],
      },
      {
        ...customSkill("second-id", "second-skill"),
        group_summaries: [
          {
            group_id: 4,
            group_name: "Ops",
            permission: null,
            installation_policy: "NOT_AVAILABLE",
          },
        ],
      },
    ];
    render(<SkillsPage />);
    const user = setupUser();
    await user.click(screen.getByRole("checkbox", { name: "Select all" }));

    const filter = screen.getByRole("combobox", { name: "Filter by group" });
    expect(filter).toHaveValue("All groups");
    await user.click(filter);
    await user.click(screen.getByRole("option", { name: "Ops" }));

    expect(
      screen.getByRole("row", { name: "Open second-skill" })
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("row", { name: "Open first-skill" })
    ).not.toBeInTheDocument();
    expect(screen.getByText("1 selected")).toBeInTheDocument();

    await user.type(screen.getByPlaceholderText("Search skills..."), "first");
    expect(screen.getByText("No matching skills")).toBeInTheDocument();
    expect(
      screen.getByText(
        "No skills match these filters. Try a different filter or search."
      )
    ).toBeInTheDocument();
  });

  it("clears the group filter when its group leaves every summary", async () => {
    const ops = {
      group_id: 4,
      group_name: "Ops",
      permission: null,
      installation_policy: "NOT_AVAILABLE" as const,
    };
    const design = { ...ops, group_id: 3, group_name: "Design" };
    skillsData.customs = [
      { ...customSkill("first-id", "first-skill"), group_summaries: [design] },
      { ...customSkill("second-id", "second-skill"), group_summaries: [ops] },
    ];
    const { rerender } = render(<SkillsPage />);
    const user = setupUser();
    await user.click(screen.getByRole("combobox", { name: "Filter by group" }));
    await user.click(screen.getByRole("option", { name: "Ops" }));
    expect(
      screen.queryByRole("row", { name: "Open first-skill" })
    ).not.toBeInTheDocument();

    skillsData = {
      ...skillsData,
      customs: [
        {
          ...customSkill("first-id", "first-skill"),
          group_summaries: [design],
        },
        { ...customSkill("second-id", "second-skill"), group_summaries: [] },
      ],
    };
    rerender(<SkillsPage />);
    skillsData = {
      ...skillsData,
      customs: [
        {
          ...customSkill("first-id", "first-skill"),
          group_summaries: [design],
        },
        { ...customSkill("second-id", "second-skill"), group_summaries: [ops] },
      ],
    };
    rerender(<SkillsPage />);

    expect(screen.getByRole("row", { name: "Open first-skill" })).toBeVisible();
    expect(
      screen.getByRole("row", { name: "Open second-skill" })
    ).toBeVisible();
  });

  it("shows no group filter when no skill has group summaries", () => {
    render(<SkillsPage />);
    expect(
      screen.queryByRole("combobox", { name: "Filter by group" })
    ).not.toBeInTheDocument();
  });

  it("deletes an invalid skill only after confirmation and drops it from the list", async () => {
    skillsData.customs = [
      {
        ...customSkill("invalid-id", "invalid-skill"),
        is_valid: false,
        user_permission: "OWNER",
        member_visible: true,
      },
    ];
    mockBulkUpdateSkills.mockResolvedValue({
      succeeded: ["invalid-id"],
      failed: [],
    });
    render(<SkillsPage />);
    const user = setupUser();
    await user.click(
      screen.getByRole("button", { name: "More actions for invalid-skill" })
    );
    await user.click(screen.getByRole("menuitem", { name: "Delete" }));
    expect(mockBulkUpdateSkills).not.toHaveBeenCalled();
    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveTextContent("invalid-skill");
    await user.click(within(dialog).getByRole("button", { name: "Delete" }));
    await waitFor(() =>
      expect(mockBulkUpdateSkills).toHaveBeenCalledWith({
        action: "delete",
        skill_ids: ["invalid-id"],
      })
    );
    await waitFor(() =>
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument()
    );
    // The list drops the deleted skill without waiting for a refetch.
    const drop = mockMutate.mock.calls.find(
      ([key, updater]) =>
        key === SWR_KEYS.userSkills && typeof updater === "function"
    )?.[1] as ((current: SkillsList) => SkillsList) | undefined;
    expect(drop?.(skillsData).customs).toEqual([]);
    expect(mockMutate).toHaveBeenCalledWith(SWR_KEYS.chatSkills);
  });

  it("keeps an invalid skill and reports a failed delete", async () => {
    skillsData.customs = [
      {
        ...customSkill("invalid-id", "invalid-skill"),
        is_valid: false,
        user_permission: "OWNER",
        member_visible: true,
      },
    ];
    mockBulkUpdateSkills.mockRejectedValue(new Error("Delete failed"));
    render(<SkillsPage />);
    const user = setupUser();
    await user.click(
      screen.getByRole("button", { name: "More actions for invalid-skill" })
    );
    await user.click(screen.getByRole("menuitem", { name: "Delete" }));
    await user.click(
      within(screen.getByRole("dialog")).getByRole("button", {
        name: "Delete",
      })
    );
    await waitFor(() =>
      expect(mockToastError).toHaveBeenCalledWith("Delete failed")
    );
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(
      screen.getByRole("row", { name: "Open invalid-skill", hidden: true })
    ).toBeInTheDocument();
  });

  it("opens the upload form on the admin create page", async () => {
    const user = setupUser();
    render(<SkillsPage />);

    await user.click(screen.getByRole("button", { name: "Create a skill" }));
    await user.click(screen.getAllByText("Upload a skill")[0]!);

    expect(mockRouterReplace).toHaveBeenCalledWith("/admin/skills/new?upload=");
  });
});
