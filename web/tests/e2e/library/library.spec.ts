import fs from "fs";
import path from "path";
import { expect, test } from "@tests/e2e/fixtures/base";
import { ChatPage } from "@tests/e2e/chat/ChatPage";
import { LibraryPage } from "@tests/e2e/pages/LibraryPage";
import { sendMessage } from "@tests/e2e/utils/chatActions";
import {
  buildMockPublishFilesStream,
  mockChatEndpoint,
  resetTurnCounter,
} from "@tests/e2e/utils/chatMock";
import { TEST_ADMIN2_CREDENTIALS } from "@tests/e2e/constants";
import { apiLogin } from "@tests/e2e/utils/auth";
import {
  createLibraryFolder,
  deleteLibraryFolder,
  deleteLibraryItem,
  getMyFilesRootId,
  uploadLibraryTextFile,
  uploadLibraryTextVersion,
} from "@tests/e2e/utils/library";

const PAST_FOCUS_THROTTLE_MS = 6_000;

// Works in the admin user's Library, which other specs share, so it runs alone.
test.describe("Library", () => {
  let createdFolderId: string | null = null;
  let createdFileIds: string[] = [];

  test.afterEach(async ({ page }) => {
    // Files first: a moved file goes away with its folder.
    for (const fileId of createdFileIds) {
      const res = await page.request.get(`/api/library/files/${fileId}`);
      if (res.ok()) await deleteLibraryItem(page.request, "file", fileId);
    }
    createdFileIds = [];
    if (createdFolderId) {
      await deleteLibraryFolder(page.request, createdFolderId);
      createdFolderId = null;
    }
  });

  test("@exclusive an unknown Library URL says so in the Library", async ({
    page,
  }) => {
    const library = new LibraryPage(page);
    await page.goto("/app/library/no-such-page");
    await expect(page).toHaveURL(/\/app\/library\/no-such-page$/);
    await expect(library.notFound).toBeVisible();
  });

  test("@exclusive old All and Recent URLs open the home", async ({ page }) => {
    await page.goto("/app/library/all");
    await expect(page).toHaveURL(/\/app\/library$/);
    await page.goto("/app/library/recent");
    await expect(page).toHaveURL(/\/app\/library$/);
  });

  test("@exclusive creates a folder, opens it and goes back with the breadcrumb", async ({
    page,
  }) => {
    const library = new LibraryPage(page);
    const folderName = `E2E folder ${Date.now()}`;

    await library.gotoMyFiles();
    const folderId = await library.submitNewFolder(folderName);
    createdFolderId = folderId;
    await library.expectFolderCreated(folderName);

    await library.openFolder(folderName, folderId);

    await library.goBackWithBreadcrumb("My files");
    await library.expectOnMyFiles();
    await expect(library.row(folderName)).toBeVisible();
  });

  test("@exclusive renames a file, deletes two files and sees them gone", async ({
    page,
  }) => {
    const library = new LibraryPage(page);
    const stamp = Date.now();
    const rootId = await getMyFilesRootId(page.request);
    const folderId = await createLibraryFolder(
      page.request,
      rootId,
      `E2E actions ${stamp}`
    );
    createdFolderId = folderId;
    for (const name of ["draft.txt", "notes.txt", "todo.txt"]) {
      await uploadLibraryTextFile(page.request, folderId, name);
    }

    await library.gotoFolder(folderId);
    await expect(library.row("draft.txt")).toBeVisible();

    await library.renameRow("draft.txt", "final.txt");
    await expect(library.row("final.txt")).toBeVisible();
    await expect(library.row("draft.txt")).toHaveCount(0);

    await library.deleteRow("notes.txt");
    await expect(library.row("notes.txt")).toHaveCount(0);
    await library.deleteRow("todo.txt");
    await expect(library.row("notes.txt")).toHaveCount(0);
    await expect(library.row("todo.txt")).toHaveCount(0);
    await expect(library.row("final.txt")).toBeVisible();
  });

  test("@exclusive moves two files into a folder", async ({ page }) => {
    const library = new LibraryPage(page);
    const stamp = Date.now();
    const folderName = `E2E move target ${stamp}`;
    const fileNames = [`e2e-move-a-${stamp}.txt`, `e2e-move-b-${stamp}.txt`];

    const rootId = await getMyFilesRootId(page.request);
    createdFolderId = await createLibraryFolder(
      page.request,
      rootId,
      folderName
    );
    for (const name of fileNames) {
      createdFileIds.push(
        await uploadLibraryTextFile(page.request, rootId, name, name)
      );
    }

    await library.gotoMyFiles();
    for (const name of fileNames) await library.moveRowInto(name, folderName);
    for (const name of fileNames) {
      await expect(library.row(name)).toHaveCount(0);
    }

    await library.openFolder(folderName, createdFolderId);
    for (const name of fileNames) {
      await expect(library.row(name)).toBeVisible();
    }
  });

  test("@exclusive uploads the same file twice and keeps both", async ({
    page,
  }) => {
    const library = new LibraryPage(page);
    const stamp = Date.now();
    const rootId = await getMyFilesRootId(page.request);
    createdFolderId = await createLibraryFolder(
      page.request,
      rootId,
      `E2E upload ${stamp}`
    );
    const file = {
      name: `notes-${stamp}.txt`,
      mimeType: "text/plain",
      buffer: Buffer.from("First upload\n"),
    };

    await library.gotoFolder(createdFolderId);
    const first = await library.uploadFile(file);
    expect(first.status).toBe("uploaded");
    // A plain upload folds the tray to its title.
    await expect(library.uploadTray).toContainText("1 uploaded");
    await expect(library.row(file.name)).toBeVisible();

    const second = await library.uploadFile({
      ...file,
      buffer: Buffer.from("Second upload\n"),
    });
    expect(second.status).toBe("name_taken");
    const kept = await library.keepBoth();
    const keptName = `notes-${stamp} (2).txt`;
    expect(kept.file?.name).toBe(keptName);
    await expect(library.uploadTray).toContainText(`Uploaded as ${keptName}`);
    await expect(library.row(keptName)).toBeVisible();
    await expect(library.row(file.name)).toBeVisible();
  });

  test("@exclusive Replace after the file changed asks Replace or Keep both again", async ({
    page,
  }) => {
    const library = new LibraryPage(page);
    const stamp = Date.now();
    const rootId = await getMyFilesRootId(page.request);
    createdFolderId = await createLibraryFolder(
      page.request,
      rootId,
      `E2E replace ${stamp}`
    );
    const name = `plan-${stamp}.txt`;
    const fileId = await uploadLibraryTextFile(
      page.request,
      createdFolderId,
      name,
      "v1\n"
    );

    await library.gotoFolder(createdFolderId);
    const clash = await library.uploadFile({
      name,
      mimeType: "text/plain",
      buffer: Buffer.from("mine\n"),
    });
    expect(clash.status).toBe("name_taken");
    // Someone else saves a version while the clash dialog is open.
    expect(
      await uploadLibraryTextVersion(page.request, fileId, name, "theirs\n", 1)
    ).toBe(2);

    const replaced = await library.replace();
    expect(replaced).toMatchObject({
      stale: true,
      conflict: { current_version: 2, current: { newest_version: 2 } },
    });
    // The name-clash dialog opens again, about the new version.
    await expect(library.nameClashDialog).toContainText("v2");
    await expect(library.uploadRow(name)).toContainText(
      "Changed since you opened it: v2"
    );

    const again = await library.replace({ changed: true });
    expect(again).toMatchObject({
      stale: false,
      outcome: { status: "uploaded" },
    });
    await expect(library.uploadRow(name)).toContainText(
      "Added as a new version"
    );
    const current = await page.request.get(`/api/library/files/${fileId}`);
    const view: { newest_version: number } = await current.json();
    expect(view.newest_version).toBe(3);
  });

  test("@exclusive shows why a blocked file type is refused", async ({
    page,
  }) => {
    const library = new LibraryPage(page);
    const stamp = Date.now();
    const rootId = await getMyFilesRootId(page.request);
    createdFolderId = await createLibraryFolder(
      page.request,
      rootId,
      `E2E blocked ${stamp}`
    );
    const name = `tool-${stamp}.exe`;
    const buffer = Buffer.from(
      Array.from({ length: 4096 }, (_, index) => index % 256)
    );

    await library.gotoFolder(createdFolderId);
    const outcome = await library.uploadFile({
      name,
      mimeType: "application/octet-stream",
      buffer,
    });
    expect(outcome.status).toBe("rejected");
    expect(outcome.reason).toBeTruthy();
    await expect(library.uploadRow(name)).toContainText(outcome.reason ?? "");
    await expect(library.row(name)).toHaveCount(0);
  });

  test("@exclusive sees an opened file in All and deletes files for good", async ({
    page,
  }) => {
    const library = new LibraryPage(page);
    const stamp = Date.now();
    const keptName = `e2e-recent-${stamp}.txt`;
    const deletedName = `e2e-delete-${stamp}.txt`;
    const rootId = await getMyFilesRootId(page.request);
    const folderId = await createLibraryFolder(
      page.request,
      rootId,
      `E2E views ${stamp}`
    );
    createdFolderId = folderId;
    const keptId = await uploadLibraryTextFile(
      page.request,
      folderId,
      keptName
    );
    const deletedId = await uploadLibraryTextFile(
      page.request,
      folderId,
      deletedName
    );

    // Opening the file page records the view.
    await library.gotoFile(keptId, keptName);
    await library.gotoView("all");
    await expect(library.row(keptName)).toBeVisible();

    // A delete from a list row asks first, then the file is gone.
    await library.deleteRow(keptName);
    const keptGone = await page.request.get(`/api/library/files/${keptId}`);
    expect(keptGone.status()).toBe(404);

    // A delete from the file's own page goes back to its folder.
    await library.gotoFile(deletedId, deletedName);
    await library.deleteOpenFile(deletedName);
    await page.waitForURL(
      (url) => url.pathname === `/app/library/folders/${folderId}`
    );
    const gone = await page.request.get(`/api/library/files/${deletedId}`);
    expect(gone.status()).toBe(404);
  });

  test("@exclusive another user sees the not-found page and no name, also from an artifact link", async ({
    page,
    browser,
  }) => {
    const stamp = Date.now();
    const folderName = `E2E private ${stamp}`;
    const fileName = `secret-${stamp}.txt`;
    const rootId = await getMyFilesRootId(page.request);
    const folderId = await createLibraryFolder(
      page.request,
      rootId,
      folderName
    );
    createdFolderId = folderId;
    const fileId = await uploadLibraryTextFile(
      page.request,
      folderId,
      fileName
    );

    // A second org member, who does not own the folder or the file.
    const context = await browser.newContext({
      storageState: { cookies: [], origins: [] },
    });
    try {
      const otherPage = await context.newPage();
      await apiLogin(
        otherPage,
        TEST_ADMIN2_CREDENTIALS.email,
        TEST_ADMIN2_CREDENTIALS.password
      );
      const other = new LibraryPage(otherPage);
      await other.expectNotAvailable(
        other.filePath(fileId),
        "This file is not available",
        fileName
      );
      await other.expectNotAvailable(
        other.folderPath(folderId),
        "Folder not found",
        folderName
      );
      // An old artifact link stays on the link page, with no file name.
      await otherPage.goto(`/app/artifacts/${fileId}`);
      await expect(other.fileUnavailable).toBeVisible();
      await expect(otherPage).toHaveURL(
        new RegExp(`/app/artifacts/${fileId}$`)
      );
      await expect(other.textOnPage(fileName)).toHaveCount(0);
    } finally {
      await context.close();
    }
  });

  test("@exclusive a chat card shows a published file's new name and folder", async ({
    page,
  }) => {
    const chatPage = new ChatPage(page);
    const stamp = Date.now();
    const folderName = `E2E chat card ${stamp}`;
    const oldName = `e2e-draft-${stamp}.txt`;
    const newName = `e2e-final-${stamp}.txt`;
    const rootId = await getMyFilesRootId(page.request);
    createdFolderId = await createLibraryFolder(
      page.request,
      rootId,
      folderName
    );
    const fileId = await uploadLibraryTextFile(page.request, rootId, oldName);
    createdFileIds.push(fileId);
    const published = await page.request.get(`/api/library/files/${fileId}`);
    const view: { file_id: string } = await published.json();

    resetTurnCounter();
    await page.clock.install();
    await chatPage.goto();
    await mockChatEndpoint(
      page,
      buildMockPublishFilesStream(
        [
          {
            fileId: view.file_id,
            name: oldName,
            title: null,
            path: `/home/onyx/${oldName}`,
            displayPath: oldName,
            size: 32,
            mimeType: "text/plain",
            artifactId: fileId,
            version: 1,
          },
        ],
        "The draft is ready."
      )
    );
    await sendMessage(page, "Write the draft");
    await chatPage.expectLibraryFileCard(oldName, "My files", fileId);

    // Rename and move the file after the chat published it. The card reads
    // the file again when the window gets focus, but not in the first seconds
    // after the last read (SWR's `focusThrottleInterval`).
    const renamed = await page.request.patch(`/api/library/files/${fileId}`, {
      data: { name: newName },
    });
    expect(renamed.ok(), await renamed.text()).toBeTruthy();
    const moved = await page.request.post("/api/library/move", {
      data: {
        items: [{ kind: "file", id: fileId }],
        target_folder_id: createdFolderId,
      },
    });
    expect(moved.ok(), await moved.text()).toBeTruthy();
    await page.clock.fastForward(PAST_FOCUS_THROTTLE_MS);
    await page.evaluate(() => window.dispatchEvent(new Event("focus")));

    await chatPage.expectLibraryFileCard(
      newName,
      `My files › ${folderName}`,
      fileId
    );
    await expect(chatPage.libraryFileCard(oldName)).toHaveCount(0);
  });

  test("@exclusive a phone keeps the breadcrumb on one line", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    const library = new LibraryPage(page);
    const folderId = await library.stubFolderPath([
      "Planning",
      "Q1 drafts with a fairly long folder name to test truncation behavior",
    ]);
    await library.gotoFolder(folderId);
    await library.expectBreadcrumbFits(12);
  });

  test("@exclusive restores v1 from the Versions tab and sees v3 at the top", async ({
    page,
  }) => {
    const library = new LibraryPage(page);
    const name = `e2e-versions-${Date.now()}.txt`;
    const rootId = await getMyFilesRootId(page.request);
    const fileId = await uploadLibraryTextFile(
      page.request,
      rootId,
      name,
      "first draft\n"
    );
    createdFileIds.push(fileId);
    const second = await uploadLibraryTextVersion(
      page.request,
      fileId,
      name,
      "second draft\n",
      1
    );
    expect(second).toBe(2);

    await library.gotoFile(fileId, name);
    await library.openVersionsTab();
    await library.expectNewestVersion(2);
    await expect(library.versionRows).toHaveCount(2);

    await library.restoreVersion(1, 3);
    await library.expectNewestVersion(3);
    await expect(library.versionRows).toHaveCount(3);
  });

  test("@exclusive opens a PDF with its preview and Details", async ({
    page,
  }) => {
    const library = new LibraryPage(page);
    const fileId = await library.stubFile({
      name: "Q1 plan.pdf",
      mimeType: "application/pdf",
      body: fs.readFileSync(path.join(__dirname, "../fixtures/two_pages.pdf")),
    });
    await library.gotoFile(fileId, "Q1 plan.pdf");
    await library.expectPdfPreview();
    await library.expectDetails("My files › Planning");
  });

  test("@exclusive opens a CSV with its preview and Details", async ({
    page,
  }) => {
    const library = new LibraryPage(page);
    const fileId = await library.stubFile({
      name: "people.csv",
      mimeType: "text/csv",
      body: Buffer.from("name,age\nAlice,30\nBob,25\n"),
    });
    await library.gotoFile(fileId, "people.csv");
    await library.expectCsvPreview("Alice");
    await library.expectDetails("My files › Planning");
  });
});
