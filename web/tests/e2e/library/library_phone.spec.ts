import { expect, test, type Locator } from "@tests/e2e/fixtures/base";
import { LibraryPage } from "@tests/e2e/pages/LibraryPage";
import {
  createLibraryFolder,
  deleteLibraryFolder,
  getMyFilesRootId,
  uploadLibraryTextFile,
} from "@tests/e2e/utils/library";

const PHONE = { width: 390, height: 844 };

/** The dialog fits in the phone's width. */
async function expectFits(dialog: Locator): Promise<void> {
  await expect(dialog).toBeVisible();
  const box = await dialog.boundingBox();
  expect(box).not.toBeNull();
  expect(box?.x ?? -1).toBeGreaterThanOrEqual(0);
  expect((box?.x ?? 0) + (box?.width ?? 0)).toBeLessThanOrEqual(PHONE.width);
}

// Works in the admin user's Library, which other specs share, so it runs alone.
test.describe("Library on a phone", () => {
  let folderId: string | null = null;

  test.beforeEach(async ({ page }) => {
    await page.setViewportSize(PHONE);
  });

  test.afterEach(async ({ page }) => {
    if (folderId) {
      await deleteLibraryFolder(page.request, folderId);
      folderId = null;
    }
  });

  test("@exclusive every Library page and dialog fits 390 px", async ({
    page,
  }) => {
    const library = new LibraryPage(page);
    const stamp = Date.now();
    const rootId = await getMyFilesRootId(page.request);
    folderId = await createLibraryFolder(
      page.request,
      rootId,
      `E2E phone folder with a long name ${stamp}`
    );
    const name = `phone-notes-with-a-long-file-name-${stamp}.txt`;
    const fileId = await uploadLibraryTextFile(
      page.request,
      folderId,
      name,
      "hello\n"
    );

    await library.gotoMyFiles();
    await library.expectNoHorizontalScroll();

    await library.gotoFolder(folderId);
    await expect(library.row(name)).toBeVisible();
    await library.expectNoHorizontalScroll();

    await library.chooseRowAction(name, "Move");
    await expectFits(library.moveDialog);
    await page.keyboard.press("Escape");
    await expect(library.moveDialog).toBeHidden();

    await library.newMenuButton.click();
    await page.getByRole("menuitem", { name: "New folder" }).click();
    await expectFits(page.getByRole("dialog"));
    await page.keyboard.press("Escape");

    await library.gotoFile(fileId, name);
    await library.expectNoHorizontalScroll();
    await library.expectFileHeaderInset();
    await library.expectDetailsReachable();
    await library.openVersionsTab();
    await library.expectNoHorizontalScroll();

    await library.gotoView("all");
    await library.expectNoHorizontalScroll();
    await library.expectHeaderIcon();

    // The switch goes between the views with the sidebar closed.
    await expect(library.viewSwitch).toBeVisible();
    await library.viewSwitchTab("My files").click();
    await page.waitForURL((url) => url.pathname === "/app/library/my-files");
    await expect(library.viewSwitchTab("My files")).toHaveAttribute(
      "aria-selected",
      "true"
    );
  });
});
