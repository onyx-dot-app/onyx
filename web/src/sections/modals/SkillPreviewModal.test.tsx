import { render, screen, setupUser } from "@tests/setup/test-utils";
import SkillPreviewModal, {
  SkillInstructionsPanel,
} from "@/sections/modals/SkillPreviewModal";
import type { SkillPreview } from "@/lib/skills/types";

const mockUseSWR = jest.fn();

jest.mock("swr", () => ({
  __esModule: true,
  ...jest.requireActual("swr"),
  default: (...args: unknown[]) => mockUseSWR(...args),
}));

function preview(overrides: Partial<SkillPreview> = {}): SkillPreview {
  return {
    source: "custom",
    id: "skill-id",
    name: "CRM lookup",
    description: "Looks up CRM records",
    author_email: "owner@example.com",
    instructions_markdown: "Look up the requested record.",
    files: [],
    ...overrides,
  };
}

describe("SkillPreviewModal", () => {
  it("loads the preview only while the modal is open", () => {
    mockUseSWR.mockClear();
    mockUseSWR.mockReturnValue({
      data: preview(),
      error: undefined,
      isLoading: false,
    });
    const { rerender } = render(
      <SkillPreviewModal open={false} skillId="skill-id" onClose={jest.fn()} />
    );
    expect(mockUseSWR).toHaveBeenLastCalledWith(null, expect.anything());
    rerender(<SkillPreviewModal open skillId="skill-id" onClose={jest.fn()} />);
    expect(mockUseSWR).toHaveBeenLastCalledWith(
      expect.stringContaining("skill-id"),
      expect.anything()
    );
    expect(screen.getByText("CRM lookup")).toBeVisible();
  });

  it("shows the unavailable reason of the caller", () => {
    mockUseSWR.mockReturnValue({
      data: preview(),
      error: undefined,
      isLoading: false,
    });

    render(
      <SkillPreviewModal
        open
        skillId="skill-id"
        unavailableReason="Not available in this workspace."
        onClose={jest.fn()}
      />
    );

    expect(screen.getByText("Skill unavailable")).toBeInTheDocument();
    expect(
      screen.getByText("Not available in this workspace.")
    ).toBeInTheDocument();
  });
});

test.each([
  ["Use: staging", '"Use: staging"'],
  ["true", '"true"'],
  ["2024", '"2024"'],
  ["null", '"null"'],
])(
  "the SKILL.md source keeps the description %s a string",
  async (description, written) => {
    render(
      <SkillInstructionsPanel
        instructionsMarkdown="Deploy it."
        frontmatter={{ name: "deploy", description }}
      />
    );

    await setupUser().click(
      screen.getByRole("button", { name: "Show source" })
    );

    expect(
      screen.getByText(`name: deploy\ndescription: ${written}`, {
        exact: false,
        normalizer: (text) => text,
      })
    ).toBeInTheDocument();
  }
);
