import {
  act,
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import SkillReviewRequests from "@/sections/skills/SkillReviewRequests";
import type { SkillReviewRequest } from "@/lib/skills/types";

const mockFetch = jest.fn();
const mockReviewSkillVersion = jest.fn();
const mockToast = { success: jest.fn(), info: jest.fn(), error: jest.fn() };

jest.mock("@/lib/fetcher", () => ({
  ...jest.requireActual("@/lib/fetcher"),
  errorHandlingFetcher: (...args: unknown[]) => mockFetch(...args),
}));

jest.mock("@/lib/skills/api", () => ({
  ...jest.requireActual("@/lib/skills/api"),
  reviewPluginVersion: (...args: unknown[]) => mockReviewSkillVersion(...args),
}));

jest.mock("@opal/layouts", () => ({
  ...jest.requireActual("@opal/layouts"),
  toast: {
    success: (...args: unknown[]) => mockToast.success(...args),
    info: (...args: unknown[]) => mockToast.info(...args),
    error: (...args: unknown[]) => mockToast.error(...args),
  },
}));

/** Opens the requests from the banner. */
async function openRequests() {
  await setupUser().click(
    await screen.findByRole("button", { name: /^Review$/ })
  );
}

function request(
  overrides: Partial<SkillReviewRequest> = {}
): SkillReviewRequest {
  return {
    skill_id: "skill-1",
    name: "report-writer",
    version_id: "version-1",
    version_number: 1,
    published_version_number: null,
    author_email: "author@example.com",
    version_created_at: "2026-11-01T10:00:00Z",
    ...overrides,
  };
}

describe("SkillReviewRequests", () => {
  beforeEach(() => {
    mockFetch.mockReset().mockImplementation(async (url: string) => {
      if (url === "/api/plugins/review-requests") {
        return [
          request(),
          request({
            skill_id: "skill-2",
            name: "weekly-report",
            version_id: "version-9",
            version_number: 3,
            published_version_number: 2,
          }),
        ];
      }
      const files: Record<string, unknown> = {
        "/api/plugins/skill-1/versions/version-1": {
          description: "Writes reports.",
          instructions_markdown: "Report writer instructions.",
          files: [{ path: "templates/report.md", size: 2048 }],
          plugin: null,
        },
        "/api/plugins/skill-2/versions/version-9": {
          description: "Writes the weekly report.",
          instructions_markdown: "Weekly report instructions.",
          files: [{ path: "chart.py", size: 300 }],
          plugin: null,
        },
        "/api/plugins/skill-2/versions/version-9/changes": [
          { path: "SKILL.md", status: "modified", size: 40 },
          { path: "chart.py", status: "added", size: 300 },
          { path: "old.csv", status: "removed", size: 10 },
        ],
        "/api/plugins/skill-1/versions/version-1/file?path=SKILL.md": {
          text: "---\nname: report-writer\nlicense: MIT\n---\nReport writer instructions.",
          published_text: null,
        },
        "/api/plugins/skill-2/versions/version-9/file?path=SKILL.md": {
          text: "# Weekly report\nNew step.\n",
          published_text: "# Weekly report\nOld step.\n",
        },
        "/api/plugins/skill-2/versions/version-9/file?path=chart.py": {
          text: "import csv\nplot()\n",
          published_text: null,
        },
      };
      if (url in files) return files[url];
      throw new Error(`unexpected ${url}`);
    });
    mockReviewSkillVersion.mockReset().mockResolvedValue({});
    Object.values(mockToast).forEach((fn) => fn.mockReset());
  });

  it("lists each pending request with its version and author", async () => {
    render(<SkillReviewRequests onReviewed={jest.fn()} />);
    await openRequests();

    expect(await screen.findByText("report-writer")).toBeVisible();
    expect(
      screen.getByText("2 skills are waiting to be published")
    ).toBeVisible();
    expect(screen.getByText("v1 · First publish")).toBeVisible();
    expect(screen.getByText("v3 · Update from v2")).toBeVisible();
    expect(screen.getAllByText("author@example.com")).toHaveLength(2);
    expect(mockFetch).toHaveBeenCalledWith("/api/plugins/review-requests");
  });

  it("finds a request by its name, and opens the list again with no search", async () => {
    const user = setupUser();
    render(<SkillReviewRequests onReviewed={jest.fn()} />);
    await openRequests();
    const list = await screen.findByRole("dialog");

    await user.type(
      within(list).getByRole("searchbox", { name: "Search requests" }),
      "weekly"
    );
    expect(within(list).getByText("weekly-report")).toBeVisible();
    expect(within(list).queryByText("report-writer")).not.toBeInTheDocument();

    await user.click(within(list).getByRole("button", { name: "Close" }));
    await openRequests();

    const reopened = await screen.findByRole("dialog");
    expect(
      within(reopened).getByRole("searchbox", { name: "Search requests" })
    ).toHaveValue("");
    expect(within(reopened).getByText("report-writer")).toBeVisible();
  });

  it("lists an update's files beside the selected file's diff", async () => {
    const user = setupUser();
    render(<SkillReviewRequests onReviewed={jest.fn()} />);
    await openRequests();
    await user.click(
      await screen.findByRole("button", { name: "Review weekly-report" })
    );

    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveAccessibleName(/^weekly-report/);
    expect(dialog).toHaveAccessibleDescription("v3 · Update from v2");
    // SKILL.md, which the preview does not list, opens first on its diff.
    expect(
      within(dialog).getByRole("treeitem", { name: /SKILL\.md/ })
    ).toHaveTextContent("Modified");
    expect(await within(dialog).findByText("New step.")).toBeVisible();
    expect(within(dialog).getByText("Old step.")).toBeVisible();

    await user.click(
      within(dialog).getByRole("treeitem", { name: /chart\.py/ })
    );
    expect(await within(dialog).findByText("plot()")).toBeVisible();
    await user.click(
      within(dialog).getByRole("treeitem", { name: /old\.csv/ })
    );
    expect(
      within(dialog).getByText("This file is not in this version.")
    ).toBeVisible();
    expect(
      within(dialog).getByRole("button", { name: "Download ZIP" })
    ).toBeVisible();
    expect(mockReviewSkillVersion).not.toHaveBeenCalled();
  });

  it("shows a first publish's SKILL.md as stored, with its files", async () => {
    const user = setupUser();
    render(<SkillReviewRequests onReviewed={jest.fn()} />);
    await openRequests();
    await user.click(
      await screen.findByRole("button", { name: "Review report-writer" })
    );

    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByText("license: MIT")).toBeVisible();
    expect(
      within(dialog).getByRole("treeitem", { name: "templates" })
    ).toHaveAttribute("aria-expanded", "true");
    expect(
      within(dialog).getByRole("treeitem", { name: "report.md" })
    ).toBeVisible();
    expect(mockFetch).not.toHaveBeenCalledWith(
      "/api/plugins/skill-1/versions/version-1/changes"
    );
  });

  it("lists exactly a plugin's own files", async () => {
    const user = setupUser();
    const files = {
      "/api/plugins/review-requests": [
        request({ skill_id: "plugin-1", version_id: "version-5" }),
      ],
      "/api/plugins/plugin-1/versions/version-5": {
        description: "A plugin.",
        instructions_markdown: "",
        files: [
          { path: "README.md", size: 10 },
          { path: "SKILL.md", size: 20 },
          { path: "skills/notes/SKILL.md", size: 30 },
        ],
        plugin: { skills: [], integrations: [], manifest: null },
      },
      "/api/plugins/plugin-1/versions/version-5/file?path=SKILL.md": {
        text: "The plugin's root skill.",
        published_text: null,
      },
    };
    mockFetch.mockImplementation(async (url: string) => {
      if (url in files) return files[url as keyof typeof files];
      throw new Error(`unexpected ${url}`);
    });
    render(<SkillReviewRequests onReviewed={jest.fn()} />);
    await openRequests();
    await user.click(
      await screen.findByRole("button", { name: "Review report-writer" })
    );

    const dialog = await screen.findByRole("dialog");
    // A root SKILL.md the plugin has opens first and is listed once, beside
    // the one in the notes folder.
    expect(
      await within(dialog).findByText("The plugin's root skill.")
    ).toBeVisible();
    expect(
      within(dialog).getByRole("region", { name: "SKILL.md" })
    ).toBeVisible();
    expect(
      within(dialog).getAllByRole("treeitem", { name: "SKILL.md" })
    ).toHaveLength(2);
    expect(
      within(dialog).getByRole("treeitem", { name: "notes" })
    ).toHaveAttribute("aria-expanded", "true");
  });

  it("shows at most 2,000 lines of a long file", async () => {
    const user = setupUser();
    const long = Array.from({ length: 2500 }, (_, i) => `row ${i + 1}`).join(
      "\n"
    );
    const files: Record<string, unknown> = {
      "/api/plugins/review-requests": [request()],
      "/api/plugins/skill-1/versions/version-1": {
        description: "Writes reports.",
        instructions_markdown: "",
        files: [],
        plugin: null,
      },
      "/api/plugins/skill-1/versions/version-1/file?path=SKILL.md": {
        text: long,
        published_text: null,
      },
    };
    mockFetch.mockImplementation(async (url: string) => {
      if (url in files) return files[url];
      throw new Error(`unexpected ${url}`);
    });
    render(<SkillReviewRequests onReviewed={jest.fn()} />);
    await openRequests();
    await user.click(
      await screen.findByRole("button", { name: "Review report-writer" })
    );

    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByText("row 2000")).toBeVisible();
    expect(within(dialog).queryByText("row 2001")).not.toBeInTheDocument();
    expect(
      within(dialog).getByText(
        "Showing the first 2,000 lines. Download the ZIP to see the whole file."
      )
    ).toBeVisible();
  });

  it("approves a request from the review and refreshes the skills", async () => {
    const user = setupUser();
    const onReviewed = jest.fn();
    render(<SkillReviewRequests onReviewed={onReviewed} />);
    await openRequests();

    await user.click(
      await screen.findByRole("button", { name: "Review weekly-report" })
    );
    const dialog = await screen.findByRole("dialog");
    await within(dialog).findByText("New step.");
    await user.click(within(dialog).getByRole("button", { name: "Approve" }));

    await waitFor(() =>
      expect(mockReviewSkillVersion).toHaveBeenCalledWith(
        "skill-2",
        "version-9",
        "approve",
        undefined
      )
    );
    expect(mockToast.success).toHaveBeenCalledWith(
      "Published version 3 of weekly-report."
    );
    expect(onReviewed).toHaveBeenCalledTimes(1);
    await waitFor(() =>
      expect(
        screen.queryByRole("dialog", { name: /^weekly-report/ })
      ).not.toBeInTheDocument()
    );
  });

  it("keeps Approve off while the version content cannot load", async () => {
    const user = setupUser();
    mockFetch.mockImplementation(async (url: string) => {
      if (url === "/api/plugins/review-requests") return [request()];
      throw new Error("boom");
    });
    render(<SkillReviewRequests onReviewed={jest.fn()} />);
    await openRequests();

    await user.click(
      await screen.findByRole("button", { name: "Review report-writer" })
    );
    const dialog = await screen.findByRole("dialog");

    expect(
      await within(dialog).findByText("Couldn't load this version")
    ).toBeVisible();
    expect(
      within(dialog).getByRole("button", { name: "Approve" })
    ).toBeDisabled();
    expect(within(dialog).getByRole("button", { name: "Deny" })).toBeEnabled();
  });

  it("shows the server detail when an approve hits a name clash", async () => {
    const user = setupUser();
    mockReviewSkillVersion.mockRejectedValue(
      new Error("A published skill named report-writer already exists.")
    );
    const onReviewed = jest.fn();
    const consoleError = jest
      .spyOn(console, "error")
      .mockImplementation(() => {});
    render(<SkillReviewRequests onReviewed={onReviewed} />);
    await openRequests();

    await user.click(
      await screen.findByRole("button", { name: "Review report-writer" })
    );
    const dialog = await screen.findByRole("dialog");
    await within(dialog).findByText("Report writer instructions.");
    await user.click(within(dialog).getByRole("button", { name: "Approve" }));

    await waitFor(() =>
      expect(mockToast.error).toHaveBeenCalledWith(
        "A published skill named report-writer already exists."
      )
    );
    expect(onReviewed).not.toHaveBeenCalled();
    expect(screen.getByRole("dialog")).toBeVisible();
    expect(consoleError).toHaveBeenCalledWith(
      "Failed to approve skill publish request",
      expect.any(Error)
    );
    consoleError.mockRestore();
  });

  it("denies a request with a reason from the review", async () => {
    const user = setupUser();
    render(<SkillReviewRequests onReviewed={jest.fn()} />);
    await openRequests();

    await user.click(
      await screen.findByRole("button", { name: "Review report-writer" })
    );
    const review = await screen.findByRole("dialog");
    await user.click(within(review).getByRole("button", { name: "Deny" }));
    expect(await screen.findByText("Deny v1 of report-writer?")).toBeVisible();
    const denyStep = screen.getByRole("dialog");
    expect(mockReviewSkillVersion).not.toHaveBeenCalled();
    await user.type(
      within(denyStep).getByRole("textbox"),
      "Remove the API key."
    );
    await user.click(within(denyStep).getByRole("button", { name: "Deny" }));

    await waitFor(() =>
      expect(mockReviewSkillVersion).toHaveBeenCalledWith(
        "skill-1",
        "version-1",
        "deny",
        "Remove the API key."
      )
    );
    expect(mockToast.success).toHaveBeenCalledWith(
      "Denied version 1 of report-writer."
    );
  });

  it("comes back to the page of the list that the review was opened from", async () => {
    const user = setupUser();
    const many = Array.from({ length: 12 }, (_, index) =>
      request({
        skill_id: `skill-${index + 1}`,
        name: `skill-${String(index + 1).padStart(2, "0")}`,
        version_id: `version-${index + 1}`,
      })
    );
    mockFetch.mockImplementation(async (url: string) => {
      if (url === "/api/plugins/review-requests") return many;
      if (url === "/api/plugins/skill-12/versions/version-12")
        return {
          description: "",
          instructions_markdown: "Instructions.",
          files: [],
          plugin: null,
        };
      if (url.startsWith("/api/plugins/skill-12/versions/version-12/file"))
        return { text: "Instructions.", published_text: null };
      throw new Error(`unexpected ${url}`);
    });
    render(<SkillReviewRequests onReviewed={jest.fn()} />);
    await openRequests();
    expect(await screen.findByText("skill-10")).toBeVisible();
    expect(screen.queryByText("skill-12")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Next page" }));
    await user.click(
      await screen.findByRole("button", { name: "Review skill-12" })
    );
    const review = await screen.findByRole("dialog");
    // A review beside the list closes the list with it in a browser, which
    // jsdom does not show. Stacked on the list, it leaves the list open.
    expect(review).toHaveAttribute("data-nested");
    await user.click(within(review).getByRole("button", { name: "Close" }));

    expect(await screen.findByText("skill-12")).toBeVisible();
    expect(screen.queryByText("skill-10")).not.toBeInTheDocument();
  });

  it("sorts every request, not only the shown page", async () => {
    const user = setupUser();
    const many = Array.from({ length: 12 }, (_, index) =>
      request({
        skill_id: `skill-${index + 1}`,
        name: `skill-${String(index + 1).padStart(2, "0")}`,
        version_id: `version-${index + 1}`,
      })
    );
    mockFetch.mockImplementation(async (url: string) => {
      if (url === "/api/plugins/review-requests") return many;
      throw new Error(`unexpected ${url}`);
    });
    render(<SkillReviewRequests onReviewed={jest.fn()} />);
    await openRequests();
    expect(await screen.findByText("skill-01")).toBeVisible();

    // One click sorts up, which is the given order. A second sorts down.
    const header = screen.getByRole("columnheader", { name: /Name/ });
    await user.click(within(header).getByRole("button"));
    await user.click(within(header).getByRole("button"));

    expect(await screen.findByText("skill-12")).toBeVisible();
    expect(screen.queryByText("skill-01")).not.toBeInTheDocument();
  });

  it("closes the list with its last request, so a later request does not open it", async () => {
    const user = setupUser();
    let pending = [request()];
    mockFetch.mockImplementation(async (url: string) => {
      if (url === "/api/plugins/review-requests") return pending;
      if (url === "/api/plugins/skill-1/versions/version-1")
        return {
          description: "",
          instructions_markdown: "Instructions.",
          files: [],
          plugin: null,
        };
      if (url.startsWith("/api/plugins/skill-1/versions/version-1/file"))
        return { text: "Instructions.", published_text: null };
      throw new Error(`unexpected ${url}`);
    });
    mockReviewSkillVersion.mockImplementation(async () => {
      pending = [];
      return {};
    });
    render(<SkillReviewRequests onReviewed={jest.fn()} />, {
      swrConfig: { focusThrottleInterval: 0 },
    });
    await openRequests();
    await user.click(
      await screen.findByRole("button", { name: "Review report-writer" })
    );
    await user.click(await screen.findByRole("button", { name: "Approve" }));
    await waitFor(() =>
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument()
    );

    pending = [request({ version_id: "version-2", version_number: 2 })];
    act(() => {
      window.dispatchEvent(new Event("focus"));
    });

    expect(
      await screen.findByText("1 skill is waiting to be published")
    ).toBeVisible();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("goes back from the deny step to the review", async () => {
    const user = setupUser();
    render(<SkillReviewRequests onReviewed={jest.fn()} />);
    await openRequests();

    await user.click(
      await screen.findByRole("button", { name: "Review report-writer" })
    );
    await user.click(
      within(await screen.findByRole("dialog")).getByRole("button", {
        name: "Deny",
      })
    );
    await user.click(await screen.findByRole("button", { name: "Back" }));

    expect(
      await screen.findByRole("button", { name: "Approve" })
    ).toBeVisible();
    expect(mockReviewSkillVersion).not.toHaveBeenCalled();
  });

  it("renders nothing when no skills wait for review", async () => {
    mockFetch.mockResolvedValue([]);
    const { container } = render(
      <SkillReviewRequests onReviewed={jest.fn()} />
    );

    await waitFor(() => expect(mockFetch).toHaveBeenCalled());
    expect(container).toBeEmptyDOMElement();
  });

  it("renders nothing when the list fails to load", async () => {
    mockFetch.mockRejectedValue(new Error("boom"));
    const { container } = render(
      <SkillReviewRequests onReviewed={jest.fn()} />
    );

    await waitFor(() => expect(mockFetch).toHaveBeenCalled());
    expect(container).toBeEmptyDOMElement();
  });
});
