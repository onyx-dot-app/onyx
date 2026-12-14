import { expect, test } from "@tests/e2e/fixtures/base";
import { ChatPage } from "@tests/e2e/chat/ChatPage";
import { AppShellPage } from "@tests/e2e/pages/AppShellPage";
import { LibraryPage } from "@tests/e2e/pages/LibraryPage";
import {
  mockLibrary,
  mockLibraryFile,
  mockLibraryFolder,
} from "@tests/e2e/utils/libraryMock";
import {
  buildMockPublishFilesStream,
  mockChatEndpoint,
} from "@tests/e2e/utils/chatMock";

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

  await shell.expectRailTabCurrent("library");

  // Edit in chat brings the empty chat beside the file, with the file
  // mentioned in the composer, and the user is in Chats
  await library.editInChat();
  await shell.expectRailTabCurrent("chat");
  await shell.expectChatSidebar();
  await expect(
    new ChatPage(page).inputBar.fileMention("plan.md")
  ).toBeVisible();
  await library.expectFilePage("plan.md", PLAN_TEXT);
});

test("the open file's tab shows the version that its chat saves", async ({
  page,
}) => {
  // Another chat made the file, so the new chat's Files list leaves it out
  const plan = { ...PLAN, chat_id: "6f1c1b8e-1d2a-4c3b-9e4f-5a6b7c8d9e10" };
  const newText = "Ship the Library in two releases.";
  const reply = "I updated the plan.";
  await mockLibrary(page, {
    files: [plan],
    texts: { [plan.file_id]: `# Plan\n\n${PLAN_TEXT}\n` },
  });
  const second = `${plan.id}-v2`;
  await page.route(`**/api/chat/file/${second}*`, (route) =>
    route.fulfill({
      contentType: "text/markdown",
      body: `# Plan\n\n${newText}\n`,
    })
  );
  await mockChatEndpoint(
    page,
    buildMockPublishFilesStream(
      [
        {
          fileId: second,
          name: "plan.md",
          title: null,
          path: "/plan.md",
          displayPath: "plan.md",
          size: 64,
          mimeType: "text/markdown",
          artifactId: plan.id,
          version: 2,
          chatId: plan.chat_id,
        },
      ],
      reply
    )
  );
  const library = new LibraryPage(page);
  await new AppShellPage(page).goto(`/app?libraryFile=${plan.id}`);
  await library.expectFilePage("plan.md", PLAN_TEXT);

  await library.editInChat();
  const { inputBar } = new ChatPage(page);
  await expect(inputBar.fileMention("plan.md")).toBeVisible();
  const sent = page.waitForRequest("**/api/chat/send-chat-message");
  await inputBar.typeText("Plan two releases");
  await inputBar.sendButton.click();
  // The message mentions the file, so the chat's sandbox keeps its newest
  // version
  expect((await sent).postDataJSON().mentions).toEqual([
    { type: "file", library_file_id: plan.id, name: "plan.md" },
  ]);
  await expect(new ChatPage(page).answerText(reply)).toBeVisible();
  await library.expectFilePage("plan.md", newText);
});

test("Edit in chat opens the file's chat once it has one", async ({ page }) => {
  const chatId = "6f1c1b8e-1d2a-4c3b-9e4f-5a6b7c8d9e11";
  await mockLibrary(page, {
    files: [PLAN],
    texts: { [PLAN.file_id]: `# Plan\n\n${PLAN_TEXT}\n` },
    chats: { [PLAN.id]: chatId },
  });
  const shell = new AppShellPage(page);
  const library = new LibraryPage(page);
  await shell.goto(`/app?libraryFile=${PLAN.id}`);
  await library.expectFilePage("plan.md", PLAN_TEXT);

  await library.editInChat();
  await shell.expectUrl(new RegExp(`/app\\?chatId=${chatId}$`));
});

test("a card without a preview shows a placeholder page with the extension", async ({
  page,
}) => {
  const docx = mockLibraryFile(
    "6f1c1b8e-1d2a-4c3b-9e4f-5a6b7c8d9e03",
    "Budget notes.docx",
    {
      mime_type:
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
      size: 2048,
      uploaded: true,
    }
  );
  await mockLibrary(page, { folders: [DECKS], files: [PLAN, docx] });
  const library = new LibraryPage(page);
  await library.goto();
  for (const scheme of ["light", "dark"] as const) {
    // next-themes reads the theme from localStorage
    await page.evaluate(
      (theme) => localStorage.setItem("theme", theme),
      scheme
    );
    await page.reload();
    await library.expectShown();
    await expect(page.locator("html")).toHaveClass(
      scheme === "dark" ? /\bdark\b/ : /^(?!.*\bdark\b)/
    );
    const placeholder = library
      .card("file", "Budget notes.docx")
      .getByTestId("FileThumbnail/placeholder");
    await expect(placeholder).toBeVisible();
    await expect(placeholder).toHaveText("DOCX");
  }
  // The header holds the toolbar and, once opened, the search field
  await page.getByRole("button", { name: "Search", exact: true }).click();
  await expect(page.getByPlaceholder("Search files by name")).toBeFocused();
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

test("a delete asks first, then deletes the file or folder for good", async ({
  page,
}) => {
  const suffix = Date.now().toString(36);
  const fileName = `delete-me-${suffix}.md`;
  const folderName = `Delete folder ${suffix}`;
  const uploaded = await page.request.post("/api/library/files", {
    multipart: {
      file: {
        name: fileName,
        mimeType: "text/markdown",
        buffer: Buffer.from("# Delete me\n"),
      },
    },
  });
  expect(uploaded.ok()).toBeTruthy();
  const file = (await uploaded.json()) as { id: string };
  const created = await page.request.post("/api/library/folders", {
    data: { name: folderName },
  });
  expect(created.ok()).toBeTruthy();
  const folder = (await created.json()) as { id: string };
  const inFolder = await page.request.post("/api/library/files", {
    multipart: {
      folder_id: folder.id,
      file: {
        name: `inside-${suffix}.md`,
        mimeType: "text/markdown",
        buffer: Buffer.from("# Inside\n"),
      },
    },
  });
  expect(inFolder.ok()).toBeTruthy();
  const inside = (await inFolder.json()) as { id: string };

  const library = new LibraryPage(page);
  await library.goto();

  // Cancel keeps the file
  let dialog = await library.chooseDelete("file", fileName);
  await expect(dialog).toContainText(
    "This file and all its versions will be deleted. You cannot undo this."
  );
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await expect(dialog).toBeHidden();
  await expect(library.card("file", fileName)).toBeVisible();

  dialog = await library.chooseDelete("file", fileName);
  await dialog.getByRole("button", { name: "Delete" }).click();
  await expect(page.getByText(`Deleted “${fileName}”`)).toBeVisible();
  await expect(library.card("file", fileName)).toHaveCount(0);
  expect(
    (await page.request.get(`/api/library/files/${file.id}`)).status()
  ).toBe(404);

  dialog = await library.chooseDelete("folder", folderName);
  await expect(dialog).toContainText(
    "This folder and everything in it will be deleted. You cannot undo this."
  );
  await dialog.getByRole("button", { name: "Delete" }).click();
  await expect(page.getByText(`Deleted “${folderName}”`)).toBeVisible();
  await expect(library.card("folder", folderName)).toHaveCount(0);
  expect(
    (await page.request.get(`/api/library/folders/${folder.id}`)).status()
  ).toBe(404);
  expect(
    (await page.request.get(`/api/library/files/${inside.id}`)).status()
  ).toBe(404);

  // The Trash is gone
  await expect(page.getByRole("tab", { name: "Trash" })).toHaveCount(0);
});

test("the file panel's menu deletes the file after the dialog", async ({
  page,
}) => {
  const fileName = `panel-${Date.now().toString(36)}.md`;
  const uploaded = await page.request.post("/api/library/files", {
    multipart: {
      file: {
        name: fileName,
        mimeType: "text/markdown",
        buffer: Buffer.from("# Panel\n"),
      },
    },
  });
  expect(uploaded.ok()).toBeTruthy();
  const file = (await uploaded.json()) as { id: string };
  const shell = new AppShellPage(page);
  const library = new LibraryPage(page);
  await page.goto(`/app?libraryFile=${file.id}`);
  await library.expectFilePage(fileName, "Panel");

  await page.getByRole("button", { name: "More actions" }).click();
  await page.getByRole("menuitem", { name: "Delete" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText(`Delete “${fileName}”?`);
  await dialog.getByRole("button", { name: "Delete" }).click();

  await expect(page.getByText(`Deleted “${fileName}”`)).toBeVisible();
  await shell.expectUrl(/\/app\/library$/);
  await expect(page.getByText("This file is not available")).toHaveCount(0);
  expect(
    (await page.request.get(`/api/library/files/${file.id}`)).status()
  ).toBe(404);
});

test("the Library sidebar shows the folder tree and the views", async ({
  page,
}) => {
  const upload = {
    ...mockLibraryFile("6f1c1b8e-1d2a-4c3b-9e4f-5a6b7c8d9e03", "data.csv"),
    uploaded: true,
  };
  await mockLibrary(page, { folders: [DECKS], files: [PLAN, upload] });
  const queries: URLSearchParams[] = [];
  await page.route("**/api/library/recent?*", (route) => {
    const params = new URL(route.request().url()).searchParams;
    queries.push(params);
    route.fulfill({
      json: {
        items: params.get("source") === "UPLOAD" ? [upload] : [PLAN, upload],
        next_cursor: null,
      },
    });
  });
  const shell = new AppShellPage(page);
  const library = new LibraryPage(page);
  await shell.goto("/app/library");

  await shell.sidebarLink("Decks").click();
  await shell.expectUrl(new RegExp(`/app/library/folders/${DECKS.id}$`));

  await shell.sidebarLink("Uploads").click();
  await shell.expectUrl(/\/app\/library\/views\/uploads$/);
  await expect(page.getByRole("heading", { name: "Uploads" })).toBeVisible();
  await expect(library.fileCard("data.csv")).toBeVisible();
  await expect(library.fileCard("plan.md")).toHaveCount(0);
  expect(queries.at(-1)?.get("source")).toBe("UPLOAD");
});
