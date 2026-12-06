import {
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
      if (url === "/api/plugins/skill-1/versions/version-1") {
        return {
          description: "Writes reports.",
          instructions_markdown: "Report writer instructions.",
          frontmatter:
            "name: report-writer\ndescription: Writes reports.\nlicense: MIT",
          files: [
            { path: "SKILL.md", size: 40 },
            { path: "templates/report.md", size: 2048 },
          ],
          plugin: null,
        };
      }
      if (url === "/api/plugins/skill-2/versions/version-9") {
        return {
          description: "Writes the weekly report.",
          instructions_markdown: "Weekly report instructions.",
          files: [{ path: "SKILL.md", size: 40 }],
          plugin: null,
        };
      }
      if (url === "/api/plugins/skill-2/versions/version-9/changes") {
        return {
          skill_md: [
            { kind: "context", text: "# Weekly report", number: 1 },
            { kind: "removed", text: "Old step.", number: 2 },
            { kind: "added", text: "New step.", number: 2 },
          ],
          files: [
            { path: "old.csv", status: "removed", size: 10 },
            { path: "chart.py", status: "added", size: 300 },
          ],
        };
      }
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

  it("opens an update review on its changes from the published version", async () => {
    const user = setupUser();
    render(<SkillReviewRequests onReviewed={jest.fn()} />);
    await openRequests();

    await user.click(
      await screen.findByRole("button", { name: "Review weekly-report" })
    );

    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveAccessibleName(/^weekly-report/);
    expect(dialog).toHaveAccessibleDescription("v3 · Update from v2");
    expect(await within(dialog).findByText("New step.")).toBeVisible();
    expect(within(dialog).getByText("Old step.")).toBeVisible();
    expect(within(dialog).getByText("+1 −1")).toBeVisible();
    expect(within(dialog).getByText("chart.py")).toBeVisible();
    expect(within(dialog).getByText("Added")).toBeVisible();
    expect(within(dialog).getByText("old.csv")).toBeVisible();
    expect(within(dialog).getByText("Removed")).toBeVisible();

    expect(within(dialog).queryByRole("tab")).not.toBeInTheDocument();
    expect(mockFetch).not.toHaveBeenCalledWith(
      "/api/plugins/skill-2/versions/version-9"
    );
    expect(mockReviewSkillVersion).not.toHaveBeenCalled();
  });

  it("shows a first publish in full, with its supporting files", async () => {
    const user = setupUser();
    render(<SkillReviewRequests onReviewed={jest.fn()} />);
    await openRequests();

    await user.click(
      await screen.findByRole("button", { name: "Review report-writer" })
    );

    const dialog = await screen.findByRole("dialog");
    expect(
      await within(dialog).findByText("Report writer instructions.")
    ).toBeVisible();
    expect(within(dialog).queryByRole("tab")).not.toBeInTheDocument();
    expect(within(dialog).getByText("templates/report.md")).toBeVisible();
    await user.click(
      within(dialog).getByRole("button", { name: "Frontmatter" })
    );
    // The stored frontmatter, with fields beyond the name and description.
    expect(await within(dialog).findByText(/license: MIT/)).toBeVisible();
    expect(within(dialog).queryByText("SKILL.md")).not.toBeInTheDocument();
    expect(mockFetch).not.toHaveBeenCalledWith(
      "/api/plugins/skill-1/versions/version-1/changes"
    );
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
        "approve"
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

  it("denies a request from the review", async () => {
    const user = setupUser();
    render(<SkillReviewRequests onReviewed={jest.fn()} />);
    await openRequests();

    await user.click(
      await screen.findByRole("button", { name: "Review report-writer" })
    );
    const dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: "Deny" }));

    await waitFor(() =>
      expect(mockReviewSkillVersion).toHaveBeenCalledWith(
        "skill-1",
        "version-1",
        "deny"
      )
    );
    expect(mockToast.success).toHaveBeenCalledWith(
      "Denied version 1 of report-writer."
    );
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
