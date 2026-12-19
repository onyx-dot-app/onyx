import { expect, test } from "@tests/e2e/fixtures/base";
import { LibraryPage } from "@tests/e2e/pages/LibraryPage";
import {
  createLibraryFolder,
  deleteLibraryFolder,
  getMyFilesRootId,
  uploadLibraryTextFile,
} from "@tests/e2e/utils/library";

const VIEWPORTS = [
  { label: "1280", width: 1280, height: 800 },
  { label: "390", width: 390, height: 844 },
];

// Works in the admin user's Library, which other specs share, so it runs alone.
test.describe("Library row menu", () => {
  let folderId: string | null = null;

  test.afterEach(async ({ page }) => {
    if (folderId) {
      await deleteLibraryFolder(page.request, folderId);
      folderId = null;
    }
  });

  for (const viewport of VIEWPORTS) {
    test(`@exclusive a file row menu shows Delete with no inner scroll at ${viewport.label} px`, async ({
      page,
    }) => {
      await page.setViewportSize({
        width: viewport.width,
        height: viewport.height,
      });
      const library = new LibraryPage(page);
      const stamp = Date.now();
      const rootId = await getMyFilesRootId(page.request);
      folderId = await createLibraryFolder(
        page.request,
        rootId,
        `E2E row menu ${viewport.label} ${stamp}`
      );
      const name = `row-menu-${viewport.label}-${stamp}.txt`;
      await uploadLibraryTextFile(page.request, folderId, name, "hello\n");

      await library.gotoFolder(folderId);
      await expect(library.row(name)).toBeVisible();

      const menu = await library.openRowMenu(name);
      // The last item: with no inner scroll, every item above it shows too.
      await library.expectMenuShowsItem(menu, "Delete");
      await menu.getByRole("menuitem", { name: "Delete", exact: true }).click();
      const dialog = page.getByRole("dialog");
      await dialog.getByRole("button", { name: "Delete", exact: true }).click();

      await expect(
        page.getByText("Deleted 1 item", { exact: true })
      ).toBeVisible();
      await expect(library.row(name)).toBeHidden();
    });
  }
});
