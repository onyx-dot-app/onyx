import { useEffect } from "react";
import { render, screen, setupUser, within } from "@tests/setup/test-utils";
import type {
  HostedPageVersion,
  PaginatedReturnHostedPageVersion,
} from "@onyx-ai/shared/api";
import { useCreateModal } from "@opal/components";
import PageVersionsModal from "@/sections/hosted-pages/PageVersionsModal";

const ARTIFACT_ID = "5b1d2c3e-0000-4000-8000-000000000000";
const VERSIONS = `/api/chat/pages/${ARTIFACT_ID}/versions?page_num=0&page_size=100`;
const CURRENT: HostedPageVersion = {
  version: 3,
  created_at: new Date(Date.now() - 2 * 60 * 60 * 1000).toISOString(),
  published_by_email: "ana@example.com",
  current: true,
};
const EARLIER: HostedPageVersion = {
  version: 2,
  created_at: new Date(Date.now() - 3 * 60 * 60 * 1000).toISOString(),
  published_by_email: null,
  current: false,
};
const LIST: PaginatedReturnHostedPageVersion = {
  items: [CURRENT, EARLIER],
  total_items: 2,
};

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status });
}

interface HarnessProps {
  restoring?: boolean;
  onView?: (version: HostedPageVersion) => void;
  onRestore?: (version: number) => void;
}

function Harness({
  restoring = false,
  onView = () => undefined,
  onRestore = () => undefined,
}: HarnessProps) {
  // `toggle` keeps its identity, so the dialog opens once.
  const { toggle, Provider } = useCreateModal();
  useEffect(() => {
    toggle(true);
  }, [toggle]);
  return (
    <Provider>
      <PageVersionsModal
        artifactId={ARTIFACT_ID}
        name="Sales dashboard"
        restoring={restoring}
        onView={onView}
        onRestore={onRestore}
      />
    </Provider>
  );
}

describe("PageVersionsModal", () => {
  let fetchMock: jest.SpiedFunction<typeof fetch>;

  beforeEach(() => {
    fetchMock = jest.spyOn(global, "fetch");
  });

  afterEach(() => jest.restoreAllMocks());

  async function rows() {
    const [current, earlier] = await screen.findAllByRole("listitem");
    if (!current || !earlier) throw new Error("The list has two rows.");
    return [within(current), within(earlier)] as const;
  }

  test("lists the versions newest first, each with its publisher and time, and marks the current one", async () => {
    fetchMock.mockResolvedValueOnce(json(LIST));
    render(<Harness />);
    const dialog = within(await screen.findByRole("dialog"));
    expect(dialog.getByText("Sales dashboard")).toBeVisible();
    const [current, earlier] = await rows();
    expect(fetchMock).toHaveBeenCalledWith(VERSIONS);
    expect(current.getByRole("button", { name: /^Version 3\b/ })).toBeEnabled();
    expect(current.getByText("Current")).toBeVisible();
    expect(current.getByText("ana@example.com · 2 hours ago")).toBeVisible();
    expect(current.queryByRole("button", { name: "Restore" })).toBeNull();
    expect(earlier.getByRole("button", { name: /^Version 2\b/ })).toBeEnabled();
    expect(earlier.queryByText("Current")).toBeNull();
    // A version with no known publisher shows its time alone.
    expect(earlier.getByText("3 hours ago")).toBeVisible();
    expect(earlier.getByRole("button", { name: "Restore" })).toBeEnabled();
  });

  test("says that the list loads until it is here", async () => {
    fetchMock.mockReturnValueOnce(new Promise(() => undefined));
    render(<Harness />);
    expect(await screen.findByText("Loading versions...")).toBeVisible();
  });

  test("a picked version and a restore go to the page", async () => {
    fetchMock.mockResolvedValueOnce(json(LIST));
    const onView = jest.fn();
    const onRestore = jest.fn();
    render(<Harness onView={onView} onRestore={onRestore} />);
    const [, earlier] = await rows();
    const user = setupUser();
    await user.click(earlier.getByRole("button", { name: /^Version 2\b/ }));
    expect(onView).toHaveBeenCalledWith(EARLIER);
    await user.click(earlier.getByRole("button", { name: "Restore" }));
    expect(onRestore).toHaveBeenCalledWith(2);
  });

  test("no second restore starts while one runs", async () => {
    fetchMock.mockResolvedValueOnce(json(LIST));
    render(<Harness restoring />);
    const [, earlier] = await rows();
    expect(earlier.getByRole("button", { name: "Restore" })).toBeDisabled();
  });

  test.each([
    [
      json({ detail: "Published artifacts are turned off." }, 403),
      "Published artifacts are turned off.",
    ],
    [json(null, 500), "Could not load the version."],
  ])("a list that does not load says why", async (response, text) => {
    fetchMock.mockResolvedValueOnce(response);
    render(<Harness />);
    expect(await screen.findByText(text)).toBeVisible();
    expect(screen.queryByRole("listitem")).toBeNull();
  });
});
