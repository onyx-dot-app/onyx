import { expect, type Locator, type Page } from "@playwright/test";
import type { LibraryFileView } from "@onyx-ai/shared/api";

const LIBRARY_PATH = "/app/library";
const MY_FILES_PATH = "/app/library/my-files";
const SUGGESTED_API_PATH = "/api/library/suggested";
const SEARCH_API_PATH = "/api/library/search";
const CREATE_FOLDER_PATH = "/api/library/folders";
const MOVE_PATH = "/api/library/move";
const UPLOAD_PATH = "/api/library/files";
const VERSION_UPLOAD_PATH = /^\/api\/library\/files\/[0-9a-f-]+\/versions$/;

export interface UploadOutcomeJson {
  status: "uploaded" | "name_taken" | "rejected";
  file?: { id: string; name: string };
  reason?: string;
}

/** The 409 body of a version upload whose expected version is not the newest. */
export interface StaleVersionJson {
  current_version: number;
  current: LibraryFileView;
}

/** What Replace gets: an upload outcome (200), or a stale version (409). */
export type ReplaceOutcome =
  | { stale: false; outcome: UploadOutcomeJson }
  | { stale: true; conflict: StaleVersionJson };

export interface UploadInput {
  name: string;
  mimeType: string;
  buffer: Buffer;
}

export type LibraryView = "all";

const VIEW_PATHS: Record<LibraryView, string> = {
  all: LIBRARY_PATH,
};

const VIEW_API_PATHS: Record<LibraryView, string> = {
  all: "/api/library/recent",
};
// Below this width (SMALL_BREAKPOINT_PX) the file header moves Ask Onyx into
// its menu.
const PHONE_MAX_WIDTH = 724;

export interface StubFile {
  name: string;
  mimeType: string;
  body: Buffer;
}

/** The Library home and the folder and file pages under /app/library. */
export class LibraryPage {
  readonly page: Page;

  constructor(page: Page) {
    this.page = page;
  }

  get newMenuButton(): Locator {
    return this.page.getByTestId("library-new");
  }

  get homeSearch(): Locator {
    return this.page.getByRole("searchbox", {
      name: "Search names in Library",
    });
  }

  /** The heading over the home's Recent table. */
  get recentHeading(): Locator {
    return this.page.getByTestId("library-recent-heading");
  }

  /** The link that asks Onyx to search the content for the typed name. */
  get askOnyxSearchLink(): Locator {
    return this.page.getByRole("link", {
      name: "Ask Onyx to search the content",
    });
  }

  /** The Home / My files switch that a phone shows. */
  get viewSwitch(): Locator {
    return this.page.getByTestId("library-view-switch");
  }

  /** A view in the phone switch, by its label. */
  viewSwitchTab(label: string): Locator {
    return this.viewSwitch.getByRole("tab", { name: label });
  }

  /** The page title (the `h1`). */
  get pageTitle(): Locator {
    return this.page.getByRole("heading", { level: 1 });
  }

  /** The top of the page title, the search and New, in CSS pixels. */
  async headerTops(): Promise<Record<"title" | "search" | "new", number>> {
    await expect(this.newMenuButton).toBeEnabled();
    const topOf = async (part: Locator) => {
      const box = await part.boundingBox();
      expect(box).not.toBeNull();
      return Math.round(box?.y ?? -1);
    };
    return {
      title: await topOf(this.pageTitle),
      search: await topOf(this.homeSearch),
      new: await topOf(this.newMenuButton),
    };
  }

  /** The title, the search and New share one row: their centers are level. */
  async expectHeaderInOneRow(): Promise<void> {
    const centers = await Promise.all(
      [this.pageTitle, this.homeSearch, this.newMenuButton].map(
        async (part) => {
          const box = await part.boundingBox();
          expect(box).not.toBeNull();
          return (box?.y ?? 0) + (box?.height ?? 0) / 2;
        }
      )
    );
    expect(Math.max(...centers) - Math.min(...centers)).toBeLessThanOrEqual(4);
  }

  get suggested(): Locator {
    return this.page.getByTestId("library-suggested");
  }

  get suggestedCards(): Locator {
    return this.page.getByTestId("library-suggested-card");
  }

  get resultsHeading(): Locator {
    return this.page.getByTestId("library-results-heading");
  }

  /** Runs `action` and waits until the home shows its Suggested and Recent reads. */
  async waitForHome(action: () => Promise<unknown>): Promise<void> {
    const suggested = this.page.waitForResponse(
      (response) =>
        new URL(response.url()).pathname === SUGGESTED_API_PATH && response.ok()
    );
    const recent = this.page.waitForResponse(
      (response) =>
        new URL(response.url()).pathname === VIEW_API_PATHS.all && response.ok()
    );
    await action();
    await Promise.all([suggested, recent]);
    await this.page.waitForURL((url) => url.pathname === LIBRARY_PATH);
  }

  /** Types `query` in the home search and waits for its results. */
  async searchHome(query: string): Promise<void> {
    const searched = this.page.waitForResponse((response) => {
      const url = new URL(response.url());
      return (
        url.pathname === SEARCH_API_PATH &&
        url.searchParams.get("q") === query &&
        response.ok()
      );
    });
    await this.homeSearch.fill(query);
    await searched;
    await expect(this.resultsHeading).toContainText(query);
  }

  get breadcrumb(): Locator {
    return this.page.getByTestId("library-breadcrumb");
  }

  /** The current (last) crumb of the breadcrumb. */
  get currentCrumb(): Locator {
    return this.breadcrumb.locator('[aria-current="page"]');
  }

  /** The chevrons between crumbs. */
  get breadcrumbSeparators(): Locator {
    return this.breadcrumb.locator("svg");
  }

  /**
   * Serves a fake drives call and a nested folder path, so the folder page
   * renders without the folder routes. Returns the deepest folder's id.
   */
  async stubFolderPath(names: string[]): Promise<string> {
    const rootId = crypto.randomUUID();
    const ids = names.map(() => crypto.randomUUID());
    const path = [
      { id: rootId, name: "My files" },
      ...names.map((name, i) => ({ id: ids[i] ?? "", name })),
    ];
    const folderView = (index: number) => {
      const node = path[index] ?? path[0]!;
      return {
        id: node.id,
        name: node.name,
        is_root: index === 0,
        parent_id: index === 0 ? null : (path[index - 1]?.id ?? null),
        searchable: true,
        breadcrumb: path.slice(0, index + 1),
      };
    };

    await this.page.route("**/api/library/drives", (route) =>
      route.fulfill({ json: [folderView(0)] })
    );
    for (let index = 0; index < path.length; index++) {
      const id = path[index]?.id ?? "";
      await this.page.route(`**/api/library/folders/${id}`, (route) =>
        route.fulfill({ json: folderView(index) })
      );
      await this.page.route(
        `**/api/library/folders/${id}/children**`,
        (route) => route.fulfill({ json: { items: [], total_items: 0 } })
      );
    }
    return ids[ids.length - 1] ?? rootId;
  }

  /**
   * Serves a fake file in a "Planning" folder and its bytes, so the file page
   * renders without the upload route. Returns the file id.
   */
  async stubFile(file: StubFile): Promise<string> {
    const rootId = crypto.randomUUID();
    const folderId = crypto.randomUUID();
    const fileId = crypto.randomUUID();
    const blobId = `library-e2e-${fileId}`;
    const root = {
      id: rootId,
      name: "My files",
      is_root: true,
      parent_id: null,
      searchable: true,
      breadcrumb: [{ id: rootId, name: "My files" }],
    };
    const view = {
      id: fileId,
      name: file.name,
      folder_id: folderId,
      newest_version: 1,
      file_id: blobId,
      size: file.body.length,
      mime_type: file.mimeType,
      updated_at: new Date().toISOString(),
      searchable: true,
      breadcrumb: [
        { id: rootId, name: "My files" },
        { id: folderId, name: "Planning" },
      ],
      origin_chat_id: null,
    };

    await this.page.route("**/api/library/drives", (route) =>
      route.fulfill({ json: [root] })
    );
    await this.page.route(`**/api/library/files/${fileId}`, (route) =>
      route.fulfill({ json: view })
    );
    await this.page.route(`**/api/chat/file/${blobId}`, (route) =>
      route.fulfill({ contentType: file.mimeType, body: file.body })
    );
    return fileId;
  }

  filePath(fileId: string): string {
    return `${LIBRARY_PATH}/files/${fileId}`;
  }

  /** `name` is the open file: its tab is the selected one. */
  async expectOpenFile(name: string): Promise<void> {
    await expect(this.fileTab(name)).toHaveAttribute("aria-selected", "true");
  }

  /**
   * Opens a file page and expects its header: the version chip and the "…"
   * menu, and above a phone's width Ask Onyx too.
   */
  async gotoFile(fileId: string, name: string): Promise<void> {
    await this.page.goto(this.filePath(fileId));
    await this.expectOpenFile(name);
    await expect(this.versionChip).toBeVisible();
    await expect(this.fileMenuButton).toBeVisible();
    if ((this.page.viewportSize()?.width ?? 0) < PHONE_MAX_WIDTH) return;
    // Ask Onyx has an href, so it renders as a link.
    await expect(
      this.fileHeader.getByRole("link", { name: "Ask Onyx", exact: true })
    ).toBeVisible();
  }

  get versionChip(): Locator {
    return this.page.getByTestId("library-version-chip");
  }

  get fileMenuButton(): Locator {
    return this.fileHeader.getByRole("button", {
      name: "More actions",
      exact: true,
    });
  }

  /** Opens the drawer on Details from the file's "…" menu. */
  async openFileDetails(): Promise<void> {
    await this.fileMenuButton.click();
    await this.page.getByRole("menuitem", { name: "Details" }).click();
    await expect(this.fileDetails).toBeVisible();
  }

  /** The page does not scroll sideways at the current viewport width. */
  async expectNoHorizontalScroll(): Promise<void> {
    const viewportWidth = this.page.viewportSize()?.width ?? 0;
    await expect
      .poll(() =>
        this.page.evaluate(() => document.documentElement.scrollWidth)
      )
      .toBeLessThanOrEqual(viewportWidth);
  }

  /** Opens Details, scrolls it into view and expects it to be visible. */
  async expectDetailsReachable(): Promise<void> {
    await this.openFileDetails();
    await this.fileDetails.scrollIntoViewIfNeeded();
    await expect(this.fileDetails).toBeInViewport();
  }

  get fileHeader(): Locator {
    return this.page.getByTestId("library-file-header");
  }

  get fileDetails(): Locator {
    return this.page.getByTestId("library-file-details");
  }

  /** The Details tab shows the file's location and its other fields. */
  async expectDetails(location: string): Promise<void> {
    await this.openFileDetails();
    await expect(
      this.page.getByRole("tab", { name: "Details", exact: true })
    ).toHaveAttribute("aria-selected", "true");
    await expect(this.fileDetails).toContainText("Location");
    await expect(this.fileDetails).toContainText(location);
    for (const label of ["Modified", "Size", "Version", "Searchable"]) {
      await expect(this.fileDetails).toContainText(label);
    }
  }

  async expectPdfPreview(): Promise<void> {
    await expect(
      this.page
        .getByRole("region", { name: "Page 1 preview", exact: true })
        .locator("canvas")
    ).toBeVisible({ timeout: 10000 });
  }

  /** The CSV shows as a grid with `cell` in it. */
  async expectCsvPreview(cell: string): Promise<void> {
    await expect(
      this.page.getByRole("cell", { name: cell, exact: true })
    ).toBeVisible();
  }

  /**
   * Loads `path` as a user who does not own the item and expects `message`,
   * as for an item that does not exist, with neither the item's name nor
   * its header shown.
   */
  async expectNotAvailable(
    path: string,
    message: string,
    hiddenName: string
  ): Promise<void> {
    await this.page.goto(path);
    await expect(this.page.getByText(message, { exact: true })).toBeVisible();
    await expect(this.textOnPage(hiddenName)).toHaveCount(0);
    await expect(this.fileHeader).toHaveCount(0);
  }

  /** Any text on the page, such as a name that must not show. */
  textOnPage(text: string): Locator {
    return this.page.getByText(text);
  }

  /** The message of a file page whose file is gone or hidden. */
  get fileUnavailable(): Locator {
    return this.page.getByText("This file is not available");
  }

  /** The row of a list that opens `name`, with its folder and its author. */
  listRow(name: string): Locator {
    return this.page.getByRole("row", { name: `Open ${name}`, exact: true });
  }

  /** The Ask Onyx button of a row; it shows on hover. */
  askOnyxButton(name: string): Locator {
    return this.page.getByRole("button", {
      name: `Ask Onyx about ${name}`,
      exact: true,
    });
  }

  async gotoFolder(folderId: string): Promise<void> {
    await this.page.goto(this.folderPath(folderId));
    await expect(this.breadcrumb).toBeVisible();
  }

  /** The current crumb stays on one line, every chevron keeps its width, and
   * the root crumb is whole. */
  async expectBreadcrumbFits(minSeparatorWidth: number): Promise<void> {
    await expect(this.currentCrumb).toBeVisible();
    await expect
      .poll(() =>
        this.currentCrumb.evaluate((element) => {
          const lineHeight = parseFloat(getComputedStyle(element).lineHeight);
          return Math.round(
            element.getBoundingClientRect().height / lineHeight
          );
        })
      )
      .toBe(1);

    const separators = this.breadcrumbSeparators;
    await expect(separators).not.toHaveCount(0);
    // The next chevron does not cover the end of "My files".
    const rootButton = this.breadcrumb.getByRole("button").first();
    const root = await rootButton.boundingBox();
    const chevron = await separators.first().boundingBox();
    expect((root?.x ?? 0) + (root?.width ?? 0)).toBeLessThanOrEqual(
      chevron?.x ?? 0
    );
    // The button's own width limit does not cut the name.
    await expect
      .poll(() =>
        rootButton.evaluate(
          (element) => element.scrollWidth - element.clientWidth
        )
      )
      .toBeLessThanOrEqual(0);
    for (const separator of await separators.all()) {
      await expect
        .poll(async () => (await separator.boundingBox())?.width ?? 0)
        .toBeGreaterThanOrEqual(minSeparatorWidth);
    }
  }

  /** A row of the list, by its accessible "Open <name>" label. */
  row(name: string): Locator {
    return this.page.getByLabel(`Open ${name}`, { exact: true });
  }

  get uploadTray(): Locator {
    return this.page.getByTestId("library-upload-tray");
  }

  /** The newest tray row whose text has `name`. */
  uploadRow(name: string): Locator {
    return this.page
      .getByTestId("library-upload-row")
      .filter({ hasText: name })
      .last();
  }

  /** Waits for the next upload request and returns its outcome. */
  private async nextUploadOutcome(
    trigger: () => Promise<void>
  ): Promise<UploadOutcomeJson> {
    const uploaded = this.page.waitForResponse(
      (response) =>
        new URL(response.url()).pathname === UPLOAD_PATH &&
        response.request().method() === "POST"
    );
    await trigger();
    const response = await uploaded;
    expect(response.ok(), await response.text()).toBeTruthy();
    const outcome: UploadOutcomeJson = await response.json();
    return outcome;
  }

  /** Picks `file` for the open folder, as New › Upload files does. */
  async uploadFile(file: UploadInput): Promise<UploadOutcomeJson> {
    return this.nextUploadOutcome(() =>
      this.page.getByLabel("Upload files", { exact: true }).setInputFiles(file)
    );
  }

  get nameClashDialog(): Locator {
    return this.page.getByRole("dialog");
  }

  /** Answers the name-clash dialog with Keep both. */
  async keepBoth(): Promise<UploadOutcomeJson> {
    await expect(this.nameClashDialog).toContainText(
      "A file with this name exists"
    );
    const outcome = await this.nextUploadOutcome(() =>
      this.nameClashDialog
        .getByRole("button", { name: "Keep both", exact: true })
        .click()
    );
    await expect(this.nameClashDialog).toBeHidden();
    return outcome;
  }

  /**
   * Answers the name-clash dialog with Replace, which posts a new version of
   * the clashing file, and returns that outcome. `changed`: the dialog asks
   * again because the file changed since the first answer.
   */
  async replace({ changed = false } = {}): Promise<ReplaceOutcome> {
    await expect(this.nameClashDialog).toContainText(
      changed ? "Changed since you opened it" : "A file with this name exists"
    );
    const uploaded = this.page.waitForResponse(
      (response) =>
        VERSION_UPLOAD_PATH.test(new URL(response.url()).pathname) &&
        response.request().method() === "POST"
    );
    await this.nameClashDialog
      .getByRole("button", { name: "Replace", exact: true })
      .click();
    const response = await uploaded;
    // A stale version (409) opens the dialog again (PRD 5.2).
    if (response.status() === 409) {
      const conflict: StaleVersionJson = await response.json();
      await expect(this.nameClashDialog).toContainText(
        "Changed since you opened it"
      );
      return { stale: true, conflict };
    }
    expect(response.ok(), await response.text()).toBeTruthy();
    const outcome: UploadOutcomeJson = await response.json();
    await expect(this.nameClashDialog).toBeHidden();
    return { stale: false, outcome };
  }

  get moveDialog(): Locator {
    return this.page.getByTestId("library-move-dialog");
  }

  /** Moves a row into `folderName`, a child of the open folder, through its menu. */
  async moveRowInto(name: string, folderName: string): Promise<void> {
    await this.chooseRowAction(name, "Move");
    await expect(this.moveDialog).toBeVisible();
    await this.moveDialog.getByText(folderName, { exact: true }).click();
    await expect(
      this.moveDialog.getByRole("radio", { name: `Pick ${folderName}` })
    ).toBeChecked();
    const moved = this.page.waitForResponse(
      (response) =>
        new URL(response.url()).pathname === MOVE_PATH &&
        response.request().method() === "POST"
    );
    await this.moveDialog
      .getByRole("button", { name: `Move into ${folderName}` })
      .click();
    const response = await moved;
    expect(response.ok(), await response.text()).toBeTruthy();
    await expect(this.moveDialog).toBeHidden();
  }

  folderPath(folderId: string): string {
    return `${LIBRARY_PATH}/folders/${folderId}`;
  }

  async gotoMyFiles(): Promise<void> {
    await this.page.goto(MY_FILES_PATH);
    await expect(this.newMenuButton).toBeVisible();
  }

  /**
   * Submits the New folder dialog. Returns the folder id from the create
   * response before any UI check, so the caller can clean up on failure.
   */
  async submitNewFolder(name: string): Promise<string> {
    await this.openNewFolderDialog();
    const dialog = this.dialog;
    await dialog.getByPlaceholder("Name the folder").fill(name);
    const created = this.page.waitForResponse(
      (response) =>
        new URL(response.url()).pathname === CREATE_FOLDER_PATH &&
        response.request().method() === "POST"
    );
    await dialog.getByRole("button", { name: "Create", exact: true }).click();
    const response = await created;
    expect(response.ok(), await response.text()).toBeTruthy();
    const folder: { id: string } = await response.json();
    return folder.id;
  }

  /** The open dialog, such as New folder or a delete confirmation. */
  get dialog(): Locator {
    return this.page.getByRole("dialog");
  }

  async openNewFolderDialog(): Promise<void> {
    await this.newMenuButton.click();
    await this.page.getByRole("menuitem", { name: "New folder" }).click();
  }

  async expectFolderCreated(name: string): Promise<void> {
    await expect(this.dialog).toBeHidden();
    await expect(this.row(name)).toBeVisible();
  }

  /** Opens a folder row and expects the page of `folderId`. */
  async openFolder(name: string, folderId: string): Promise<void> {
    await this.row(name).click();
    await this.page.waitForURL(
      (url) => url.pathname === this.folderPath(folderId)
    );
    await expect(this.breadcrumb).toContainText(name);
  }

  /** Renames a row through its menu and the Rename dialog. */
  async renameRow(name: string, newName: string): Promise<void> {
    await this.page.getByRole("button", { name: `More for ${name}` }).click();
    await this.page.getByRole("menuitem", { name: "Rename" }).click();
    const dialog = this.page.getByRole("dialog");
    await dialog.getByRole("textbox").fill(newName);
    await dialog.getByRole("button", { name: "Rename", exact: true }).click();
    await expect(dialog).toBeHidden();
  }

  /** The page of a Library URL that has no page. */
  get notFound(): Locator {
    return this.page.getByTestId("library-not-found");
  }

  /** A Library sidebar tab, such as "My files". */
  sidebarTab(name: string): Locator {
    return this.page.getByRole("link", { name, exact: true });
  }

  /** Opens the home and waits for its first page. */
  async gotoView(view: LibraryView): Promise<void> {
    const listed = this.page.waitForResponse(
      (response) =>
        new URL(response.url()).pathname === VIEW_API_PATHS[view] &&
        response.ok()
    );
    await this.page.goto(VIEW_PATHS[view]);
    await listed;
  }

  /** The file header actions end 1rem from the viewport's right edge. */
  async expectFileHeaderInset(): Promise<void> {
    const viewport = this.page.viewportSize();
    expect(viewport).not.toBeNull();
    const box = await this.fileHeader.boundingBox();
    expect(box).not.toBeNull();
    expect((box?.x ?? 0) + (box?.width ?? 0)).toBeLessThanOrEqual(
      (viewport?.width ?? 0) - 16 + 0.5
    );
  }

  /** Opens a row's menu and returns it. */
  async openRowMenu(name: string): Promise<Locator> {
    await this.page.getByRole("button", { name: `More for ${name}` }).click();
    const menu = this.page.getByRole("menu", { name: `More for ${name}` });
    await expect(menu).toBeVisible();
    return menu;
  }

  /** Opens a row's menu with a right-click on the row's name. */

  /**
   * The menu shows all its items with no inner scroll, and `item` sits
   * inside its box and the viewport.
   */
  async expectMenuShowsItem(menu: Locator, item: string): Promise<void> {
    await expect
      .poll(() =>
        menu.evaluate((element) => element.scrollHeight - element.clientHeight)
      )
      .toBeLessThanOrEqual(1);
    const menuBox = await menu.boundingBox();
    const itemBox = await menu
      .getByRole("menuitem", { name: item, exact: true })
      .boundingBox();
    const viewport = this.page.viewportSize();
    expect(menuBox).not.toBeNull();
    expect(itemBox).not.toBeNull();
    expect(viewport).not.toBeNull();
    if (!menuBox || !itemBox || !viewport) return;
    expect(itemBox.y).toBeGreaterThanOrEqual(menuBox.y);
    expect(itemBox.y + itemBox.height).toBeLessThanOrEqual(
      menuBox.y + menuBox.height + 1
    );
    expect(itemBox.y + itemBox.height).toBeLessThanOrEqual(viewport.height);
  }

  /** Picks `item` in a row's menu. */
  async chooseRowAction(name: string, item: string): Promise<void> {
    await this.page.getByRole("button", { name: `More for ${name}` }).click();
    await this.page.getByRole("menuitem", { name: item, exact: true }).click();
  }

  /**
   * Deletes a row through its menu: the confirmation names the item, and the
   * row leaves the list.
   */
  async deleteRow(name: string): Promise<void> {
    await this.chooseRowAction(name, "Delete");
    await this.confirmRowDelete(name);
  }

  /** Picks Delete in a row menu that is open, then confirms as `deleteRow`. */
  async deleteFromRowMenu(menu: Locator, name: string): Promise<void> {
    await menu.getByRole("menuitem", { name: "Delete", exact: true }).click();
    await this.confirmRowDelete(name);
  }

  private async confirmRowDelete(name: string): Promise<void> {
    const dialog = this.dialog;
    await expect(dialog).toContainText(`Delete ${name}?`);
    await dialog.getByRole("button", { name: "Delete", exact: true }).click();
    await expect(dialog).toBeHidden();
    await expect(
      this.page.getByText("Deleted 1 item", { exact: true })
    ).toBeVisible();
    await expect(this.row(name)).toBeHidden();
  }

  /** Deletes the open file from its menu; the page goes to its folder. */
  async deleteOpenFile(name: string): Promise<void> {
    await this.fileMenuButton.click();
    await this.page
      .getByRole("menuitem", { name: "Delete", exact: true })
      .click();
    const dialog = this.page.getByRole("dialog");
    await expect(dialog).toContainText(`Delete ${name}?`);
    await dialog.getByRole("button", { name: "Delete", exact: true }).click();
    await expect(dialog).toBeHidden();
    await expect(
      this.page.getByText("Deleted 1 item", { exact: true })
    ).toBeVisible();
  }

  async goBackWithBreadcrumb(label: string): Promise<void> {
    await this.breadcrumb.getByRole("button", { name: label }).click();
  }

  async expectOnMyFiles(): Promise<void> {
    await this.page.waitForURL(
      (url) =>
        url.pathname === MY_FILES_PATH || url.pathname === `${MY_FILES_PATH}/`
    );
    await expect(this.newMenuButton).toBeVisible();
  }

  /** Opens a file row and expects that file's page. */
  async openFile(name: string, fileId: string): Promise<void> {
    await this.row(name).click();
    await this.page.waitForURL((url) => url.pathname === this.filePath(fileId));
    await this.expectOpenFile(name);
  }

  get fileTabs(): Locator {
    return this.page.getByRole("tablist", { name: "Open files" });
  }

  /** All tabs in the open-files strip. */
  get allFileTabs(): Locator {
    return this.fileTabs.getByRole("tab");
  }

  /** A tab in the open-files strip; the Library tab is named "Library". */
  fileTab(name: string): Locator {
    return this.fileTabs.getByRole("tab", { name, exact: true });
  }

  /** Forgets the open tabs, so earlier runs do not show. */
  async clearFileTabs(): Promise<void> {
    await this.page.evaluate(() => {
      for (const key of Object.keys(window.localStorage)) {
        if (key.startsWith("onyx:libraryTabs:"))
          window.localStorage.removeItem(key);
      }
    });
  }

  async closeFileTab(name: string): Promise<void> {
    await this.fileTabs
      .getByRole("button", { name: `Close ${name}`, exact: true })
      .click();
  }

  get versionRows(): Locator {
    return this.page.getByTestId("library-version-row");
  }

  /** Points at a version's row, which shows its actions. */
  async hoverVersion(version: number): Promise<void> {
    await this.versionRows
      .filter({ has: this.page.getByText(`v${version}`, { exact: true }) })
      .hover();
  }

  /**
   * Opens the drawer on Versions: from the version chip, or from its tab when
   * the drawer is open (on a phone it covers the header).
   */
  async openVersionsTab(): Promise<void> {
    const versionsTab = this.page.getByRole("tab", {
      name: "Versions",
      exact: true,
    });
    if ((await this.page.getByTestId("library-file-panel").count()) > 0)
      await versionsTab.click();
    else await this.versionChip.click();
    await expect(versionsTab).toHaveAttribute("aria-selected", "true");
    await expect(this.versionRows.first()).toBeVisible();
  }

  /** Restores `version` from the Versions tab and expects the success toast. */
  async restoreVersion(version: number, newVersion: number): Promise<void> {
    const restored = this.page.waitForResponse(
      (response) =>
        new URL(response.url()).pathname.endsWith(
          `/versions/${version}/restore`
        ) && response.request().method() === "POST"
    );
    await this.hoverVersion(version);
    await this.page
      .getByRole("button", { name: `Restore version ${version}`, exact: true })
      .click();
    const response = await restored;
    expect(response.ok(), await response.text()).toBeTruthy();
    await expect(
      this.page.getByText(`Restored v${version} as v${newVersion}.`, {
        exact: true,
      })
    ).toBeVisible();
  }

  /** The top row of the Versions tab is `version`. */
  async expectNewestVersion(version: number): Promise<void> {
    await expect(this.versionRows.first()).toContainText(`v${version}`);
  }

  /** Opens one version of a file through its `?version` link. */

  /** The bar above an older version: "You are viewing version N of M". */
  get olderVersionBar(): Locator {
    return this.page.getByTestId("library-older-version");
  }

  /** The Versions tab marks the version on screen Shown, with no Open. */

  /** Restores the version on screen from the older-version bar. */

  /** Opens `version` from the Versions tab. */
  async openVersionFromDrawer(version: number): Promise<void> {
    await this.openVersionsTab();
    await this.page
      .getByLabel(`Open version ${version}`, { exact: true })
      .click();
  }

  /** Opens Compare on `version`'s row and gives the compare dialog. */
  async compareVersions(version: number, other: number): Promise<Locator> {
    await this.hoverVersion(version);
    await this.page
      .getByRole("button", {
        name: `Compare version ${version} with version ${other}`,
        exact: true,
      })
      .click();
    const dialog = this.page.getByRole("dialog");
    await expect(dialog).toContainText(
      `Compare v${Math.min(version, other)} with v${Math.max(version, other)}`
    );
    return dialog;
  }

  /** The compare dialog marks `removed` lines as removed, `added` as added. */
  async expectCompareLines(
    dialog: Locator,
    removed: string[],
    added: string[]
  ): Promise<void> {
    const diff = dialog.getByTestId("library-version-compare");
    await expect(diff.locator('tr[data-kind="removed"]')).toContainText(
      removed
    );
    await expect(diff.locator('tr[data-kind="added"]')).toContainText(added);
  }

  /** The Versions tab offers no Compare (a file that is not text). */

  /** The Open chat link of `version` in the Versions tab. */
  versionChatLink(version: number): Locator {
    return this.page.getByRole("link", {
      name: `Open the chat that made version ${version}`,
      exact: true,
    });
  }

  /** "drafted by Onyx" in the heading of the document, as a link to its chat. */
  get headingChatLink(): Locator {
    return this.page.getByTestId("library-file-origin-chat");
  }

  /** The top of the file paper in the page, in pixels. */
  async paperTop(): Promise<number> {
    const box = await this.filePaper.boundingBox();
    if (!box) throw new Error("The file paper is not on the page");
    return Math.round(box.y);
  }

  /** The legend of the change marks in the live notice. */
  get liveLegend(): Locator {
    return this.page.getByTestId("library-live-legend");
  }

  /** The live notice's Restore of the version before the change. */
  liveRestoreButton(version: number): Locator {
    return this.page.getByRole("button", {
      name: `Restore version ${version}, the version before this change`,
      exact: true,
    });
  }

  /** The text region of the live notice; empty while it says nothing. */
  get liveStatus(): Locator {
    return this.page.getByTestId("library-live-status");
  }

  get liveDismissButton(): Locator {
    return this.page.getByRole("button", { name: "Dismiss", exact: true });
  }

  get liveShowChangesButton(): Locator {
    return this.page.getByRole("button", {
      name: "Show list of changes",
      exact: true,
    });
  }

  get liveOpenNewestLink(): Locator {
    return this.page.getByRole("link", {
      name: "Open the newest version",
      exact: true,
    });
  }

  get changeRows(): Locator {
    return this.page.getByTestId("library-change-row");
  }

  get scrollCanvas(): Locator {
    return this.page.getByTestId("library-scroll-canvas");
  }

  /** The open document: paper, or for Markdown the page itself. */
  get filePaper(): Locator {
    return this.page.getByTestId(/^library-(file-paper|document-page)$/);
  }

  /** A block of the open document, found by its whole text. */
  paperBlock(text: string): Locator {
    return this.filePaper.getByText(text, { exact: true });
  }

  get paperList(): Locator {
    return this.filePaper.getByRole("list");
  }

  get paperTable(): Locator {
    return this.filePaper.getByRole("table");
  }

  /** The blocks that the change marks of a live version mark. */
  changeMarks(kind?: "added" | "changed" | "removed"): Locator {
    return this.filePaper.locator(
      kind ? `[data-library-change="${kind}"]` : "[data-library-change]"
    );
  }

  /** The screen-reader labels right before the marked blocks of `kind`. */
  changeMarkLabels(kind: "added" | "changed"): Locator {
    return this.filePaper.locator(
      `span.sr-only:has(+ [data-library-change="${kind}"])`
    );
  }

  /** The screen-reader labels of the markers of removed text. */
  get removedMarkLabels(): Locator {
    return this.changeMarks("removed").locator("span.sr-only");
  }

  /** The block right after each marker of removed text. */
  get blocksAfterRemovedMarks(): Locator {
    return this.filePaper.locator('[data-library-change="removed"] + *');
  }

  private async blockTop(block: Locator): Promise<number> {
    const box = await block.boundingBox();
    if (!box) throw new Error("The block is not on the page");
    return box.y;
  }

  /** Scrolls the paper canvas until `block` is at its top. Returns the top
   * of the block in the window. */
  async scrollBlockToTop(block: Locator): Promise<number> {
    await block.evaluate((element) =>
      element.scrollIntoView({ block: "start", behavior: "instant" })
    );
    const canvasTop = (await this.scrollCanvas.boundingBox())?.y ?? 0;
    await this.expectBlockTop(block, canvasTop);
    return this.blockTop(block);
  }

  /** `block` is `top` pixels down the window, within a pixel of rounding. */
  async expectBlockTop(block: Locator, top: number): Promise<void> {
    await expect
      .poll(async () => Math.abs((await this.blockTop(block)) - top))
      .toBeLessThanOrEqual(1);
  }

  async expectFileScrollTop(top: number): Promise<void> {
    await expect
      .poll(() => this.scrollCanvas.evaluate((canvas) => canvas.scrollTop))
      .toBe(top);
  }

  /**
   * The top of each block, in pixels from the top of the paper. Equal lists
   * before and after a change of the marks mean that no block moved.
   */
  async blockOffsets(blocks: Locator[]): Promise<number[]> {
    const paper = await this.filePaper.boundingBox();
    if (!paper) throw new Error("The file paper is not on the page");
    const offsets: number[] = [];
    for (const block of blocks) {
      const box = await block.boundingBox();
      if (!box) throw new Error("A block is not on the page");
      offsets.push(Math.round(box.y - paper.y));
    }
    return offsets;
  }
}
