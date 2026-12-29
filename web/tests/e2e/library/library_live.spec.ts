// The live file page and the change marks of a Markdown file. Another user
// saves each new version through the upload route. Only an agent's save
// through the submit function writes a change row, and no REST route does
// that, so the change-mark tests add change rows to the real feed answers in
// the browser. The rows in the fixture are what the Markdown format gives for
// its texts; `test_library_live_fixture.py` checks that.
import {
  expect,
  test,
  type APIRequestContext,
  type Browser,
  type BrowserContext,
  type Page,
} from "@tests/e2e/fixtures/base";
import type {
  ChangeKind,
  LibraryFeedEntryView,
  LibraryFileChangeView,
  LibraryFileFeedView,
} from "@/lib/library/types";
import fixture from "@tests/e2e/library/library_live_fixture.json";
import { LibraryPage } from "@tests/e2e/pages/LibraryPage";
import {
  deleteLibraryItem,
  getCurrentUserId,
  getMyFilesRootId,
  uploadLibraryTextFile,
  uploadLibraryTextVersion,
} from "@tests/e2e/utils/library";

const { v1: V1, v2: V2 } = fixture;

const PURPOSE = "Update the launch plan after the review";

function changeRow(
  baseVersion: number,
  changes: LibraryFileChangeView["changes"]
): LibraryFileChangeView {
  return {
    status: "SAVED",
    base_version: baseVersion,
    merged_over_version: null,
    format_name: "markdown",
    purpose: PURPOSE,
    changes,
    changes_total: changes.length,
  };
}

const CHANGE_KINDS: readonly ChangeKind[] = ["added", "removed", "changed"];

function unitChanges(
  rows: (typeof fixture)["v2_changes"]
): LibraryFileChangeView["changes"] {
  return rows.map((row) => {
    const kind = CHANGE_KINDS.find((known) => known === row.kind);
    if (!kind) throw new Error(`Unknown change kind ${row.kind}`);
    return { ...row, kind };
  });
}

const V2_CHANGE = changeRow(1, unitChanges(fixture.v2_changes));

interface Writer {
  context: BrowserContext;
  request: APIRequestContext;
  id: string;
  email: string;
  /** As the Library names a person: preferred name, else full name. */
  name: string | null;
}

/**
 * The owner in a second browser context, as the owner's other chat or tab
 * saves a version. Only the owner can change a Library file.
 */
async function openWriter(browser: Browser, ownerPage: Page): Promise<Writer> {
  const context = await browser.newContext({
    storageState: await ownerPage.context().storageState(),
  });
  const page = await context.newPage();
  const id = await getCurrentUserId(page.request);
  const me = await page.request.get("/api/me");
  const {
    email,
    personalization,
  }: {
    email: string;
    personalization: { name: string; preferred_name: string };
  } = await me.json();
  const name = personalization.preferred_name || personalization.name || null;
  return { context, request: page.request, id, email, name };
}

function isFeedOf(fileId: string, url: string): boolean {
  return new URL(url).pathname === `/api/library/files/${fileId}/feed`;
}

/**
 * Serves the real feed answers of `fileId` with the entries of `edits`
 * changed, as an agent's save through the submit function gives them. With
 * `gate`, each feed request waits for it first, so the versions saved in the
 * meantime arrive in one answer.
 */
async function editFeed(
  page: Page,
  fileId: string,
  edits: Record<number, Partial<LibraryFeedEntryView>>,
  gate?: Promise<void>
): Promise<void> {
  await page.route(
    (url) => isFeedOf(fileId, url.toString()),
    async (route) => {
      await gate;
      const response = await route.fetch();
      if (!response.ok()) {
        await route.fulfill({ response });
        return;
      }
      const body: LibraryFileFeedView = await response.json();
      const entries = body.entries.map((entry) => ({
        ...entry,
        ...edits[entry.version],
      }));
      await route.fulfill({ response, json: { ...body, entries } });
    }
  );
}

/** The feed entry of a version that Onyx saved for `writer`. */
function savedByOnyxFor(
  writer: Writer,
  change: LibraryFileChangeView
): Partial<LibraryFeedEntryView> {
  return {
    made_by_onyx: true,
    created_by: null,
    on_behalf_of: { id: writer.id, email: writer.email, name: writer.name },
    change,
  };
}

// Works in the admin user's Library, which other specs share, so it runs alone.
test.describe("Library live file page", () => {
  let fileId: string | null = null;
  let writer: Writer | null = null;
  let viewerContext: BrowserContext | null = null;

  test.afterEach(async ({ page }) => {
    try {
      await writer?.context.close();
      await viewerContext?.close();
      if (fileId) await deleteLibraryItem(page.request, "file", fileId);
    } finally {
      writer = null;
      viewerContext = null;
      fileId = null;
    }
  });

  async function seedFile(
    page: Page,
    browser: Browser
  ): Promise<{ id: string; name: string; writer: Writer }> {
    const name = `live-plan-${Date.now()}.md`;
    const rootId = await getMyFilesRootId(page.request);
    const id = await uploadLibraryTextFile(page.request, rootId, name, V1);
    fileId = id;
    writer = await openWriter(browser, page);
    return { id, name, writer };
  }

  test("@exclusive a new version shows live, keeps the reading position, and an explicit version starts from the top", async ({
    page,
    browser,
  }) => {
    const library = new LibraryPage(page);
    const { id, name, writer } = await seedFile(page, browser);

    await library.gotoFile(id, name);
    await expect(library.liveStatus).toHaveText("");
    await expect(
      library.paperBlock("Ship the beta to ten teams.")
    ).toBeVisible();
    // Each change of v2 is above this block.
    const readingAt = library.paperBlock("The pilot has five teams.");
    const top = await library.scrollBlockToTop(readingAt);

    await uploadLibraryTextVersion(writer.request, id, name, V2, 1);

    await expect(library.liveStatus).toHaveText(/ saved a new version$/);
    await expect(library.versionChip).toContainText("v2");
    await expect(
      library.paperBlock("Ship the beta to twelve teams.")
    ).toBeAttached();
    await library.expectBlockTop(readingAt, top);
    // An upload writes no change row: no list and no marks.
    await expect(library.liveShowChangesButton).toHaveCount(0);
    await expect(library.changeMarks()).toHaveCount(0);

    await library.liveDismissButton.click();
    await expect(library.liveStatus).toHaveText("");
    await expect(library.versionChip).toBeFocused();

    await library.openVersionFromDrawer(1);
    await page.waitForURL((url) => url.searchParams.get("version") === "1");
    await expect(
      library.paperBlock("Ship the beta to ten teams.")
    ).toBeVisible();
    await library.expectFileScrollTop(0);
    await expect(library.liveStatus).toHaveText("");
  });

  test("@exclusive one version that arrives marks only its changed Markdown blocks, with labels and no layout shift", async ({
    page,
    browser,
  }) => {
    const library = new LibraryPage(page);
    const { id, name, writer } = await seedFile(page, browser);
    await editFeed(page, id, { 2: savedByOnyxFor(writer, V2_CHANGE) });

    await library.gotoFile(id, name);
    await expect(
      library.paperBlock("Ship the beta to ten teams.")
    ).toBeVisible();
    const paperTop = await library.paperTop();

    await uploadLibraryTextVersion(writer.request, id, name, V2, 1);

    await expect(library.liveStatus).toContainText(
      "Onyx changed this file for you"
    );
    await expect(library.liveStatus).toContainText(PURPOSE);
    // The notice floats over the document: the paper does not move down.
    await expect.poll(() => library.paperTop()).toBe(paperTop);
    await expect(library.liveLegend).toBeVisible();
    await expect(library.liveRestoreButton(1)).toBeVisible();

    // The marks: three changed blocks, one added block, one removed marker.
    await expect(library.changeMarks("changed")).toHaveCount(3);
    await expect(library.changeMarks("added")).toHaveCount(1);
    await expect(library.changeMarks("removed")).toHaveCount(1);
    await expect(
      library.paperBlock("Ship the beta to twelve teams.")
    ).toHaveAttribute("data-library-change", "changed");
    // A list and a table are marked whole.
    await expect(library.paperList).toHaveAttribute(
      "data-library-change",
      "changed"
    );
    await expect(library.paperTable).toHaveAttribute(
      "data-library-change",
      "changed"
    );
    await expect(
      library.paperBlock("The launch is on the first Monday of July.")
    ).toHaveAttribute("data-library-change", "added");
    await expect(library.blocksAfterRemovedMarks).toHaveText(
      "The pilot ends in June."
    );
    for (const unchanged of [
      "Goals",
      "Steps",
      "Background",
      "The beta has no public announcement.",
      "Each step has one owner.",
      "The table lists the owners.",
      "The pilot ends in June.",
      "The pilot has five teams.",
    ]) {
      await expect(library.paperBlock(unchanged)).not.toHaveAttribute(
        "data-library-change"
      );
    }

    // Screen-reader labels.
    await expect(library.changeMarkLabels("changed")).toHaveText([
      "Changed",
      "Changed",
      "Changed",
    ]);
    await expect(library.changeMarkLabels("added")).toHaveText(["Added"]);
    await expect(library.removedMarkLabels).toHaveText([
      "Text was removed here",
    ]);

    await library.liveShowChangesButton.click();
    await expect(library.changeRows).toHaveCount(V2_CHANGE.changes.length);

    // The marks move no block: the margins after headings, a list and a
    // table stay as the prose styles give them.
    const blocks = [
      library.paperBlock("Goals"),
      library.paperBlock("Ship the beta to twelve teams."),
      library.paperBlock("The beta has no public announcement."),
      library.paperBlock("Steps"),
      library.paperList,
      library.paperBlock("Each step has one owner."),
      library.paperTable,
      library.paperBlock("The table lists the owners."),
      library.paperBlock("The pilot ends in June."),
      library.paperBlock("The launch is on the first Monday of July."),
      library.paperBlock("The pilot has five teams."),
      library.paperBlock("Background"),
    ];
    const marked = await library.blockOffsets(blocks);

    await library.liveDismissButton.click();
    await expect(library.changeMarks()).toHaveCount(0);
    await expect.poll(() => library.blockOffsets(blocks)).toEqual(marked);
  });

  test("@exclusive a rename and a delete from elsewhere show on the open page", async ({
    page,
    browser,
  }) => {
    const library = new LibraryPage(page);
    const { id, name } = await seedFile(page, browser);
    await library.gotoFile(id, name);
    await expect(
      library.paperBlock("Ship the beta to ten teams.")
    ).toBeVisible();

    // A rename makes no version, so the feed does not report it.
    const renamed = `renamed-${name}`;
    const patch = await page.request.patch(`/api/library/files/${id}`, {
      data: { name: renamed },
    });
    expect(patch.ok(), await patch.text()).toBeTruthy();
    await expect(library.fileHeader).toContainText(renamed);
    await expect(page).toHaveTitle(new RegExp(renamed));

    // The page reads its file record again and finds the file gone.
    await deleteLibraryItem(page.request, "file", id);
    fileId = null;
    await expect(library.fileUnavailable).toBeVisible();
  });
});
