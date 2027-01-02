import type {
  EditableHostedPage,
  PaginatedReturnEditableHostedPage,
  TaskPage,
} from "@onyx-ai/shared/api";
import { render, screen, setupUser } from "@tests/setup/test-utils";
import { mockFetch } from "@tests/setup/integrationTestUtils";
import { DEFAULT_SETTINGS } from "@/lib/settings/hooks";
import { SWR_KEYS } from "@/lib/swr-keys";
import TaskPagePicker from "@/sections/scheduledTasks/TaskPagePicker";

const REPORT = "11111111-0000-4000-8000-000000000000";
const TRACKER = "22222222-0000-4000-8000-000000000000";
const TRACKER_PAGE: EditableHostedPage = {
  artifact_id: TRACKER,
  name: "tracker.html",
  title: null,
  owner_email: "ana@example.com",
  role: "OWNER",
};
const PAGES: EditableHostedPage[] = [
  {
    ...TRACKER_PAGE,
    artifact_id: REPORT,
    name: "report.html",
    title: "Pipeline review",
  },
  TRACKER_PAGE,
];
const batchUrl = (batch: number) =>
  `${SWR_KEYS.editableHostedPages}?page_num=${batch}&page_size=100`;
const LIST = batchUrl(0);
const listOf = (
  items: EditableHostedPage[],
  total = items.length
): PaginatedReturnEditableHostedPage => ({ items, total_items: total });
const GONE: TaskPage = { artifact_id: REPORT, name: null, available: false };

const picker = () => screen.getByRole("combobox", { name: "Artifact" });

interface ShownPicker {
  value?: string | null;
  saved?: TaskPage | null;
  hostedPages?: boolean;
}

function show({
  value = null,
  saved = null,
  hostedPages = true,
}: ShownPicker = {}) {
  const onChange = jest.fn();
  render(<TaskPagePicker value={value} onChange={onChange} saved={saved} />, {
    swrConfig: {
      fallback: {
        [SWR_KEYS.settings]: {
          ...DEFAULT_SETTINGS,
          ee_features_enabled: false,
          hosted_pages_enabled: hostedPages,
        },
      },
    },
  });
  return onChange;
}

afterEach(() => jest.restoreAllMocks());

it("offers the user's own pages and none, and starts with none", async () => {
  const user = setupUser();
  mockFetch({ [LIST]: listOf(PAGES) });
  const onChange = show();

  expect(picker()).toHaveValue("None");
  await user.click(picker());
  // A page shows its title, with its file name beside it. A page without a
  // title shows its file name.
  expect(
    await screen.findByRole("option", { name: /Pipeline review.*report\.html/ })
  ).toBeVisible();
  await user.click(screen.getByRole("option", { name: "tracker.html" }));

  expect(onChange).toHaveBeenCalledWith(TRACKER);
});

it("names the owner of a page that another user shares with the user as editor", async () => {
  const user = setupUser();
  const shared: EditableHostedPage = {
    artifact_id: "33333333-0000-4000-8000-000000000000",
    name: "report.html",
    title: "Pipeline review",
    owner_email: "ben@example.com",
    role: "EDITOR",
  };
  mockFetch({ [LIST]: listOf([...PAGES, shared]) });
  const onChange = show();

  await user.click(picker());
  // Two pages of one name read apart: the user's own, and Ben's.
  expect(
    await screen.findByRole("option", { name: /Pipeline review.*report\.html/ })
  ).toBeVisible();
  await user.click(
    screen.getByRole("option", {
      name: /Pipeline review.*Shared by ben@example\.com/,
    })
  );
  expect(onChange).toHaveBeenCalledWith(shared.artifact_id);
  // The user's own pages name no owner.
  expect(
    screen.queryByRole("option", { name: /Shared by ana@example\.com/ })
  ).toBeNull();
});

it("offers every page of a user with more pages than one response holds", async () => {
  const user = setupUser();
  const first: EditableHostedPage[] = Array.from(
    { length: 100 },
    (_, index) => ({
      ...TRACKER_PAGE,
      artifact_id: `page-${index}`,
      name: `page-${index}.html`,
    })
  );
  const fetchMock = mockFetch({
    [LIST]: listOf(first, 101),
    [batchUrl(1)]: listOf([TRACKER_PAGE], 101),
  });
  show();

  await user.click(picker());

  expect(
    await screen.findByRole("option", { name: "tracker.html" })
  ).toBeInTheDocument();
  expect(screen.getByRole("option", { name: "page-0.html" })).toBeVisible();
  expect(fetchMock).toHaveBeenCalledTimes(2);
});

it("lets the user take the page off the automation", async () => {
  const user = setupUser();
  mockFetch({ [LIST]: listOf(PAGES) });
  const onChange = show({
    value: TRACKER,
    saved: { artifact_id: TRACKER, name: "tracker.html", available: true },
  });

  expect(await screen.findByDisplayValue("tracker.html")).toBe(picker());
  await user.click(picker());
  await user.click(screen.getByRole("option", { name: "None" }));

  expect(onChange).toHaveBeenCalledWith(null);
});

it("says that the automation's page is gone until the user chooses again", async () => {
  mockFetch({ [LIST]: listOf([TRACKER_PAGE]) });

  show({ value: REPORT, saved: GONE });

  expect(
    await screen.findByText(
      "This artifact is gone. Choose another artifact or None, then save."
    )
  ).toBeVisible();
  expect(picker()).toHaveAttribute("aria-invalid", "true");
});

it("drops the gone message once the user picked no page", async () => {
  mockFetch({ [LIST]: listOf([TRACKER_PAGE]) });

  show({ value: null, saved: GONE });

  expect(await screen.findByDisplayValue("None")).toBe(picker());
  expect(screen.queryByText(/This page is gone/)).not.toBeInTheDocument();
});

it("tells a user without pages how to get one", async () => {
  mockFetch({ [LIST]: listOf([]) });

  show();

  expect(
    await screen.findByText(
      "You have no published artifacts yet. Build an artifact in a chat and publish it, then choose it here."
    )
  ).toBeVisible();
  expect(picker()).toHaveValue("None");
});

it("offers a retry when the pages do not load", async () => {
  const user = setupUser();
  let fails = true;
  mockFetch({
    [LIST]: () => (fails ? new Response("{}", { status: 500 }) : listOf(PAGES)),
  });

  show();

  expect(
    await screen.findByText("Could not load your published artifacts.")
  ).toBeVisible();
  fails = false;
  await user.click(screen.getByRole("button", { name: "Try again" }));
  await user.click(await screen.findByRole("combobox", { name: "Artifact" }));
  expect(
    await screen.findByRole("option", { name: "tracker.html" })
  ).toBeVisible();
});

it("shows nothing while hosted pages are off and the automation names no page", () => {
  // No request: the server refuses the page list while hosted pages are off.
  const fetchMock = mockFetch({});

  show({ hostedPages: false });

  expect(screen.queryByRole("combobox")).not.toBeInTheDocument();
  expect(fetchMock).not.toHaveBeenCalled();
});

it("keeps the page of an automation while hosted pages are off, so that the user can take it off", async () => {
  const user = setupUser();
  const fetchMock = mockFetch({});
  const onChange = show({
    hostedPages: false,
    value: TRACKER,
    saved: { artifact_id: TRACKER, name: "Tracker", available: true },
  });

  expect(picker()).toHaveValue("Tracker");
  expect(
    screen.getByText(
      "Published artifacts are turned off, so runs cannot update this artifact."
    )
  ).toBeVisible();
  await user.click(picker());
  await user.click(screen.getByRole("option", { name: "None" }));

  expect(onChange).toHaveBeenCalledWith(null);
  expect(fetchMock).not.toHaveBeenCalled();
});
