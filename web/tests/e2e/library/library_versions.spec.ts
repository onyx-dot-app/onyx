import { expect, test } from "@tests/e2e/fixtures/base";
import { LibraryPage } from "@tests/e2e/pages/LibraryPage";
import {
  createLibraryFolder,
  deleteLibraryFolder,
  getMyFilesRootId,
  uploadLibraryTextFile,
  uploadLibraryTextVersion,
} from "@tests/e2e/utils/library";

// Works in the admin user's Library, which other specs share, so it runs alone.
test.describe("Library versions", () => {
  let folderId: string | null = null;

  test.afterEach(async ({ page }) => {
    if (folderId) {
      await deleteLibraryFolder(page.request, folderId);
      folderId = null;
    }
  });

  async function seedFile(
    library: LibraryPage,
    prefix: string,
    first: string
  ): Promise<{ fileId: string; name: string }> {
    const stamp = Date.now();
    const rootId = await getMyFilesRootId(library.page.request);
    folderId = await createLibraryFolder(
      library.page.request,
      rootId,
      `E2E ${prefix} ${stamp}`
    );
    const name = `${prefix}-${stamp}.txt`;
    const fileId = await uploadLibraryTextFile(
      library.page.request,
      folderId,
      name,
      first
    );
    return { fileId, name };
  }

  test("@exclusive Compare shows the lines that two text versions changed", async ({
    page,
  }) => {
    const library = new LibraryPage(page);
    const { fileId, name } = await seedFile(
      library,
      "compare",
      "same line\nold line\n"
    );
    await uploadLibraryTextVersion(
      page.request,
      fileId,
      name,
      "same line\nnew line\n",
      1
    );

    await library.gotoFile(fileId, name);
    await library.openVersionsTab();
    const dialog = await library.compareVersions(1, 2);
    await library.expectCompareLines(dialog, ["old line"], ["new line"]);
  });

  test("@exclusive an Onyx version links to the chat that made it", async ({
    page,
  }) => {
    const library = new LibraryPage(page);
    const { fileId, name } = await seedFile(library, "chat-link", "one\n");
    const chatId = crypto.randomUUID();
    // An upload has no chat: the versions read says that a chat made v1.
    await page.route(
      `**/api/library/files/${fileId}/versions`,
      async (route) => {
        if (route.request().method() !== "GET") return route.fallback();
        const response = await route.fetch();
        const versions: Record<string, unknown>[] = await response.json();
        await route.fulfill({
          response,
          json: versions.map((version) => ({
            ...version,
            created_by: null,
            made_by_onyx: true,
            chat_id: chatId,
          })),
        });
      }
    );

    await library.gotoFile(fileId, name);
    await expect(library.headingChatLink).toHaveText("Drafted by Onyx for you");
    await expect(library.headingChatLink).toHaveAttribute(
      "href",
      `/app?chatId=${chatId}`
    );
    await library.openVersionsTab();
    await expect(library.versionChatLink(1)).toHaveAttribute(
      "href",
      `/app?chatId=${chatId}`
    );
  });
});
