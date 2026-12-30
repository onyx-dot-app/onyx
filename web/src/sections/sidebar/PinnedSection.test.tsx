import { act, render, screen } from "@tests/setup/test-utils";
import type { PinnedHostedPage } from "@onyx-ai/shared/api";
import { hostedPagePath } from "@/lib/hostedPages/svc";
import PinnedSection from "@/sections/sidebar/PinnedSection";

let mockEnabled = true;
let mockPathname = "/app";

jest.mock("@/lib/settings/hooks", () => ({
  ...jest.requireActual<typeof import("@/lib/settings/hooks")>(
    "@/lib/settings/hooks"
  ),
  useSettings: () => ({ hosted_pages_enabled: mockEnabled }),
}));
jest.mock("@opal/navigation", () => ({
  ...jest.requireActual<typeof import("@opal/navigation")>("@opal/navigation"),
  usePathname: () => mockPathname,
}));

const BOARD: PinnedHostedPage = {
  artifact_id: "5b1d2c3e-0000-4000-8000-000000000001",
  name: "board.html",
  title: "Team board",
};
const NOTES: PinnedHostedPage = {
  artifact_id: "5b1d2c3e-0000-4000-8000-000000000002",
  name: "notes.html",
  title: null,
};

function json(body: unknown): Response {
  return new Response(JSON.stringify(body), { status: 200 });
}

describe("PinnedSection", () => {
  let fetchMock: jest.SpiedFunction<typeof fetch>;

  beforeEach(() => {
    fetchMock = jest.spyOn(global, "fetch");
  });

  afterEach(() => {
    jest.restoreAllMocks();
    mockEnabled = true;
    mockPathname = "/app";
  });

  async function renderSection(pages: PinnedHostedPage[]) {
    fetchMock.mockResolvedValueOnce(json(pages));
    const view = render(<PinnedSection />);
    await act(async () => {});
    return view;
  }

  test("lists each pin in pin order, as a link with the file's label", async () => {
    await renderSection([BOARD, NOTES]);
    expect(fetchMock).toHaveBeenCalledWith("/api/chat/pinned-pages");
    expect(screen.getByText("Pinned")).toBeVisible();
    const links = screen.getAllByRole("link");
    expect(links).toHaveLength(2);
    expect(links[0]).toHaveAccessibleName("Team board");
    expect(links[1]).toHaveAccessibleName("notes.html");
    expect(links[0]).toHaveAttribute("href", hostedPagePath(BOARD.artifact_id));
    expect(links[1]).toHaveAttribute("href", hostedPagePath(NOTES.artifact_id));
  });

  test("highlights the row of the open page", async () => {
    mockPathname = hostedPagePath(NOTES.artifact_id);
    await renderSection([BOARD, NOTES]);
    const [board, notes] = screen.getAllByRole("link");
    expect(notes).toHaveAttribute("aria-current", "true");
    expect(board).not.toHaveAttribute("aria-current", "true");
  });

  test("shows nothing with no pins", async () => {
    const { container } = await renderSection([]);
    expect(container).toBeEmptyDOMElement();
  });

  test("shows nothing while the first read loads", () => {
    fetchMock.mockReturnValueOnce(new Promise(() => {}));
    const { container } = render(<PinnedSection />);
    expect(container).toBeEmptyDOMElement();
  });

  test("asks for nothing and shows nothing while hosted pages are off", async () => {
    mockEnabled = false;
    const { container } = render(<PinnedSection />);
    await act(async () => {});
    expect(fetchMock).not.toHaveBeenCalled();
    expect(container).toBeEmptyDOMElement();
  });
});
