import { expect, test } from "@playwright/test";
import { ChatPage } from "@tests/e2e/chat/ChatPage";
import { AppShellPage } from "@tests/e2e/pages/AppShellPage";
import { LibraryPage } from "@tests/e2e/pages/LibraryPage";
import {
  mockLibrary,
  mockLibraryFile,
  mockLibraryFolder,
} from "@tests/e2e/utils/libraryMock";

test.use({ storageState: "admin_auth.json" });

const PLAN = mockLibraryFile("6f1c1b8e-1d2a-4c3b-9e4f-5a6b7c8d9e01", "plan.md");
const PLAN_TEXT = "Ship the Library in one release.";
const DECKS = mockLibraryFolder(
  "6f1c1b8e-1d2a-4c3b-9e4f-5a6b7c8d9e02",
  "Decks"
);

test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "ignoreErrors" });
});

test("the Library rail tab shows the user's folders and files", async ({
  page,
}) => {
  await mockLibrary(page, {
    folders: [DECKS],
    files: [PLAN],
    texts: { [PLAN.file_id]: `# Plan\n\n${PLAN_TEXT}\n` },
  });
  const shell = new AppShellPage(page);
  const library = new LibraryPage(page);
  await shell.goto("/app");

  await shell.clickRailTab("library");
  await shell.expectUrl(/\/app\/library$/);
  await library.expectShown();
  await expect(library.folderCard("Decks")).toBeVisible();
  await expect(library.fileCard("plan.md")).toBeVisible();

  await library.openFile("plan.md");
  await shell.expectUrl(new RegExp(`/app\\?libraryFile=${PLAN.id}$`));
  await library.expectFilePage("plan.md", PLAN_TEXT);

  // Ask Onyx brings the empty chat beside the file, with its question started
  await library.askOnyx();
  await expect(new ChatPage(page).inputBar.textbox).toContainText(
    `About my Library file “plan.md” (library_file_id: ${PLAN.id})`
  );
  await library.expectFilePage("plan.md", PLAN_TEXT);
});

test("an empty Library starts a new chat from a tile without sending it", async ({
  page,
}) => {
  await mockLibrary(page, {});
  const shell = new AppShellPage(page);
  const library = new LibraryPage(page);
  await library.goto();
  await library.expectEmpty();

  await library.startFrom("doc");
  await shell.expectUrl(/\/app\?user-prompt=Write\+a\+document\+about/);
  await expect(new ChatPage(page).inputBar.textbox).toHaveText(
    "Write a document about"
  );
  expect(new URL(page.url()).searchParams.get("send-on-load")).toBeNull();
});
