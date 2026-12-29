import {
  fireEvent,
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import { toast } from "@opal/layouts";
import InlineFileManagement from "@/views/admin/connectors/ConnectorDetailPage/InlineFileManagement";
import {
  CONNECTOR_FILES_PAGE_SIZE,
  type ConnectorFileInfo,
} from "@/lib/fileConnector";

// The playground caps read the settings; this test counts file-list requests.
jest.mock("@/lib/playground/hooks", () => ({
  ...jest.requireActual("@/lib/playground/hooks"),
  usePlaygroundCaps: () => ({ caps: {}, isLoading: false }),
}));

// Two files for each request, so the test needs no list of 1,000 rows.
jest.mock("@/lib/uploadGroups", () => ({
  groupConnectorFiles: (files: File[]) =>
    files.length > 2 ? [files.slice(0, 2), files.slice(2)] : [files],
}));

const CONNECTOR_ID = 7;
const TOTAL_FILES = 1000;

/** The page of a 1000-file connector that the endpoint would return. */
function filesPage(pageNum: number): ConnectorFileInfo[] {
  const start = pageNum * CONNECTOR_FILES_PAGE_SIZE;
  return Array.from({ length: CONNECTOR_FILES_PAGE_SIZE }, (_, index) => ({
    file_id: `file-${start + index}`,
    file_name: `file-${start + index}.txt`,
    file_size: 10,
  }));
}

function mockFilesEndpoint(): jest.SpyInstance {
  return jest.spyOn(global, "fetch").mockImplementation((input) => {
    const pageNum = Number(
      new URL(String(input), "http://localhost").searchParams.get("page_num") ??
        0
    );
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => ({
        files: filesPage(pageNum),
        total_items: TOTAL_FILES,
      }),
    } as Response);
  });
}

/**
 * The pager's arrows are icon-only and Opal gives them a tooltip rather than
 * an accessible name, so they are reached by position: the pager is the last
 * thing the component renders, as `< 1 >`.
 */
function nextPageButton(): HTMLElement {
  const buttons = screen.getAllByRole("button");
  const next = buttons[buttons.length - 1]!;
  expect(buttons[buttons.length - 2]).toHaveTextContent("1");
  return next;
}

afterEach(() => {
  jest.restoreAllMocks();
});

test("lists one page of files and counts every file in the connector", async () => {
  mockFilesEndpoint();

  render(
    <InlineFileManagement connectorId={CONNECTOR_ID} onRefresh={jest.fn()} />
  );

  // The first page is listed; the file after it is not rendered at all.
  expect(await screen.findByText("file-0.txt")).toBeInTheDocument();
  expect(
    screen.getByText(`file-${CONNECTOR_FILES_PAGE_SIZE - 1}.txt`)
  ).toBeInTheDocument();
  expect(
    screen.queryByText(`file-${CONNECTOR_FILES_PAGE_SIZE}.txt`)
  ).not.toBeInTheDocument();

  expect(screen.getByText("Files (1,000 files)")).toBeInTheDocument();
  expect(
    screen.getByText(`1–${CONNECTOR_FILES_PAGE_SIZE}`)
  ).toBeInTheDocument();
});

test("asks the server for one page, then for the next one", async () => {
  const user = setupUser();
  const fetchSpy = mockFilesEndpoint();

  render(
    <InlineFileManagement connectorId={CONNECTOR_ID} onRefresh={jest.fn()} />
  );
  await screen.findByText("file-0.txt");

  const firstUrl = String(fetchSpy.mock.calls[0]?.[0]);
  expect(firstUrl).toContain("page_num=0");
  expect(firstUrl).toContain(`page_size=${CONNECTOR_FILES_PAGE_SIZE}`);

  await user.click(nextPageButton());

  await waitFor(() => {
    expect(
      screen.getByText(`file-${CONNECTOR_FILES_PAGE_SIZE}.txt`)
    ).toBeInTheDocument();
  });
  expect(screen.queryByText("file-0.txt")).not.toBeInTheDocument();
  expect(
    fetchSpy.mock.calls.some((call) => String(call[0]).includes("page_num=1"))
  ).toBe(true);
});

test("counts removals against the connector, not the open page", async () => {
  const user = setupUser();
  mockFilesEndpoint();

  render(
    <InlineFileManagement connectorId={CONNECTOR_ID} onRefresh={jest.fn()} />
  );
  await screen.findByText("file-0.txt");

  await user.click(screen.getByTestId("file-manager-edit"));
  const checkboxes = await screen.findAllByRole("checkbox");
  await user.click(checkboxes[0]!);

  // One file of a thousand is marked, so the count drops by one and saving
  // is allowed — the "cannot remove every file" guard counts the connector.
  expect(screen.getByText("Files (999 files)")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: /save changes/i }));
  expect(
    await screen.findByRole("dialog", { name: /confirm file changes/i })
  ).toBeInTheDocument();
});

test("a retry sends only the files that a failed request did not add", async () => {
  const user = setupUser();
  const toastError = jest.spyOn(toast, "error");
  const fetchSpy = mockFilesEndpoint();
  const listFiles = fetchSpy.getMockImplementation()!;
  const updates: FormData[] = [];
  fetchSpy.mockImplementation((input, init) => {
    if (!(init?.body instanceof FormData)) return listFiles(input);
    updates.push(init.body);
    return Promise.resolve(
      updates.length === 2
        ? new Response('{"detail": "The disk is full."}', { status: 507 })
        : new Response("{}")
    );
  });
  async function save() {
    await user.click(screen.getByRole("button", { name: /save changes/i }));
    const dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: /confirm/i }));
  }

  const { container } = render(
    <InlineFileManagement connectorId={CONNECTOR_ID} onRefresh={jest.fn()} />
  );
  await screen.findByText("file-0.txt");
  await user.click(screen.getByTestId("file-manager-edit"));
  await user.click((await screen.findAllByRole("checkbox"))[0]!);
  fireEvent.change(container.querySelector('input[type="file"]')!, {
    target: {
      files: Array.from(
        { length: 3 },
        (_, i) => new File(["x"], `new-${i}.txt`)
      ),
    },
  });

  await save();
  await waitFor(() =>
    expect(toastError).toHaveBeenCalledWith(
      expect.stringMatching(/^Added 2 of 3 files.*The disk is full\.$/)
    )
  );
  await save();
  await waitFor(() => expect(updates).toHaveLength(3));

  expect(updates.map((body) => body.getAll("files").length)).toEqual([2, 1, 1]);
  expect(updates.map((body) => body.get("file_ids_to_remove"))).toEqual([
    '["file-0"]',
    "[]",
    "[]",
  ]);
});
