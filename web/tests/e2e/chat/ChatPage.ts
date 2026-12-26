/**
 * Page Object Model for the main chat page (/app).
 *
 * Encapsulates locators and interactions shared across chat specs so that
 * individual tests remain declarative.
 */

import { onScreen } from "@tests/e2e/utils/locators";
import {
  type Download,
  type Page,
  type Locator,
  expect,
} from "@playwright/test";
import { expectElementScreenshot } from "@tests/e2e/utils/visualRegression";
import { ShareChatDialog } from "@tests/e2e/pages/ShareChatDialog";
import { InputBar } from "@tests/e2e/chat/InputBar";

/** Set on an element to tell later whether React kept it or mounted a new one. */
const KEPT_ELEMENT_MARK = "data-e2e-kept";

interface SavedChatMessage {
  message_type: string;
  message: string;
}

/**
 * The right panel's drawn box, the page column's width and the workspace
 * row's box in one frame, in pixels.
 */
export interface PanelFrame {
  start: number;
  end: number;
  width: number;
  pageWidth: number;
  rowStart: number;
  rowEnd: number;
}

export class ChatPage {
  readonly page: Page;
  readonly inputBar: InputBar;

  readonly container: Locator;
  readonly scrollContainer: Locator;
  readonly composerRow: Locator;

  // Message collections. Only messages near the viewport are mounted, so
  // these hold the rendered ones, not the whole chat.
  readonly humanMessages: Locator;
  readonly humanMessageBubbles: Locator;
  readonly aiMessages: Locator;
  readonly agentResultsFollowUps: Locator;
  /** The cards that open a subagent. A card becomes a button, a new element,
   * once the chat lists its agent. */
  readonly subagentCards: Locator;
  /** The chat's activity menu, which opens when agents start. */
  readonly activityPanel: Locator;
  /** One Stop button per live agent in the activity menu. */
  readonly stopAgentButtons: Locator;
  /** One row per message; far from the viewport, an empty placeholder. */
  readonly messageRows: Locator;
  readonly scrollToBottomButton: Locator;
  readonly usageLimitBanner: Locator;
  /** Shows above the composer while a sent message is edited there. */
  readonly editMessageBanner: Locator;
  readonly errorBanners: Locator;
  /** The toggle at the header's end that opens and closes the right panel. */
  readonly rightPanelToggle: Locator;
  readonly publishedFilesPanel: Locator;
  /** A file tab's Download button, in the right panel's URL bar. */
  readonly rightPanelDownload: Locator;

  readonly modelSelector: Locator;
  /** A pill opens its switch list, where a row replaces that model. */
  readonly modelPills: Locator;
  readonly modelPopover: Locator;
  readonly modelSearchInput: Locator;
  /** Rows of the open list, each "selected" or "empty". */
  readonly modelOptions: Locator;
  readonly selectedModelOptions: Locator;
  readonly unselectedModelOptions: Locator;

  readonly shareMenuButton: Locator;
  readonly shareMenu: Locator;
  readonly shareDialog: ShareChatDialog;

  constructor(page: Page) {
    this.page = page;
    this.inputBar = new InputBar(page);
    this.container = page.locator("[data-main-container]");
    this.scrollContainer = page.getByTestId("chat-scroll-container");
    this.composerRow = page.getByTestId("app-composer-row");
    this.humanMessages = page.locator("#onyx-human-message");
    this.humanMessageBubbles = page.getByTestId("human-message-bubble");
    this.aiMessages = page.getByTestId("onyx-ai-message");
    this.agentResultsFollowUps = this.scrollContainer.locator(
      "[data-agent-results]"
    );
    this.subagentCards = page.locator("button[data-subagent-card]");
    this.activityPanel = page.getByRole("menu", { name: "Activity" });
    this.stopAgentButtons = this.activityPanel.getByRole("button", {
      name: /^Stop /,
    });
    this.messageRows = this.scrollContainer.locator('[id^="message-"]');
    this.scrollToBottomButton = page.getByRole("button", {
      name: "Scroll to bottom",
    });
    this.usageLimitBanner = onScreen(
      page.getByText(/you've reached the usage budget/i)
    );
    this.errorBanners = page.getByTestId("chat-error-banner");
    this.editMessageBanner = page.getByTestId("edit-message-banner");
    this.rightPanelToggle = page.getByRole("button", {
      name: "Toggle panel",
    });
    this.publishedFilesPanel = page.getByRole("complementary", {
      name: "Files",
    });
    this.rightPanelDownload = this.publishedFilesPanel.getByRole("link", {
      name: "Download",
      exact: true,
    });
    this.modelSelector = page.getByTestId("model-selector");
    this.modelPills = this.modelSelector.locator(
      "button:not([aria-label='Add Model'])"
    );
    // The listbox keeps its name in every view; the search field is gone in
    // the settings view.
    this.modelPopover = page.locator(".opal-dropdown").filter({
      has: page.getByRole("listbox", { name: "Search models..." }),
    });
    this.modelSearchInput =
      this.modelPopover.getByPlaceholder("Search models...");
    this.modelOptions = this.modelPopover.locator("[data-interactive-state]");
    this.selectedModelOptions = this.modelPopover.locator(
      '[data-interactive-state="selected"]'
    );
    this.unselectedModelOptions = this.modelPopover.locator(
      '[data-interactive-state="empty"]'
    );
    this.shareMenuButton = page.getByTestId("share-chat-button");
    this.shareMenu = page.getByRole("menu", { name: "Share or Export" });
    this.shareDialog = new ShareChatDialog(page);
  }

  humanMessage(index = 0): Locator {
    return this.humanMessages.nth(index);
  }

  aiMessage(index = 0): Locator {
    return this.aiMessages.nth(index);
  }

  /** The Onyx logo of the empty chat's welcome screen. */
  get onyxWelcome(): Locator {
    return this.page.getByTestId("onyx-logo");
  }

  /** The agent name of an agent's welcome screen. */
  get agentWelcome(): Locator {
    return this.page.getByTestId("agent-name-display");
  }

  /** The agent crumb of the chat title: the chat's agent. */
  get titleAgent(): Locator {
    return this.page.getByTestId("chat-title-agent");
  }

  /** The answers of the agents that questions named with `@`. */
  get mentionAnswers(): Locator {
    return this.scrollContainer.getByTestId("mention-answer");
  }

  starterPrompt(text: string): Locator {
    return this.page.getByText(text, { exact: true });
  }

  answerAgent(index = 0): Locator {
    return this.messageRows
      .filter({ has: this.aiMessages })
      .nth(index)
      .getByTestId("answer-agent");
  }

  private firstRunStep(): Locator {
    return this.messageRows.last().locator("[data-run-step-id]").first();
  }

  /** Marks the first step card of the latest reply. */
  async markFirstRunStep(): Promise<void> {
    const step = this.firstRunStep();
    await expect(step).toBeVisible();
    await step.evaluate(
      (element, mark) => element.setAttribute(mark, ""),
      KEPT_ELEMENT_MARK
    );
  }

  /** The rendered avatar image of agent `agentId`. */
  agentAvatarImage(agentId: number): Locator {
    return this.page
      .locator(`img[src^="/api/persona/${agentId}/avatar"]`)
      .first();
  }

  /** The frame around agent `agentId`'s avatar image, for a screenshot. */
  agentAvatarFrame(agentId: number): Locator {
    return this.agentAvatarImage(agentId).locator("..");
  }

  /** The first step card of the latest reply is the element that
   * `markFirstRunStep` marked: the reply did not mount it again. */
  async expectFirstRunStepKept(): Promise<void> {
    await expect(this.firstRunStep()).toHaveAttribute(KEPT_ELEMENT_MARK, "");
  }

  /** Each step of the latest reply shows once. */
  async expectRunStepsShownOnce(): Promise<void> {
    const steps = this.messageRows.last().locator("[data-run-step-id]");
    await expect
      .poll(async () => {
        const ids = await steps.evaluateAll((elements) =>
          elements.map((element) => element.getAttribute("data-run-step-id"))
        );
        return ids.length > 0 && new Set(ids).size === ids.length;
      })
      .toBe(true);
  }

  /** Images a tool generated for an AI message, shown at the top of its answer. */
  generatedImages(index = 0): Locator {
    return this.aiMessage(index).getByRole("img", {
      name: "Chat attachment",
      exact: true,
    });
  }

  /** The download cards of the files that an AI message published. */
  publishedFileCards(index = 0): Locator {
    return this.aiMessage(index).getByRole("button", { name: /^Preview / });
  }

  /** A published file's card, by the title it shows (else its file name). */
  publishedFileCard(title: string, index = 0): Locator {
    return this.publishedFileCards(index).filter({ hasText: title });
  }

  /** Opens all of an AI message's published files in the panel. */
  async viewAllPublishedFiles(count: number, index = 0): Promise<void> {
    await this.aiMessage(index)
      .getByRole("button", { name: `View all ${count} files` })
      .click();
  }

  /** Checks a published file's card: its details and download link. */
  async expectPublishedFile(
    title: string,
    {
      fileName,
      details,
      href,
    }: { fileName: string; details: RegExp; href: string },
    index = 0
  ): Promise<void> {
    const card = this.publishedFileCard(title, index);
    await expect(card).toBeVisible();
    await expect(card).toHaveAccessibleName(`Preview ${fileName}`);
    await expect(card).toContainText(details);
    const download = card.getByRole("link", { name: "Download" });
    await expect(download).toHaveAttribute("href", href);
    await expect(download).toHaveAttribute("download", fileName);
  }

  /** A published file's preview in the Files panel, by its title or name. */
  publishedFilePreview(title: string): Locator {
    return this.publishedFilesPanel.getByRole("region", {
      name: `Preview of ${title}`,
    });
  }

  /**
   * Opens a reply card's file in the right panel and checks that markdown
   * shows as a document: its heading, not the source.
   */
  async expectMarkdownPreview(title: string, heading: string): Promise<void> {
    await this.publishedFileCard(title).click();
    const preview = this.publishedFilePreview(title);
    await expect(preview.getByRole("heading", { name: heading })).toBeVisible();
    await expect(preview).not.toContainText(`# ${heading}`);
  }

  /**
   * Opens a reply card's file in the right panel and checks that it shows as
   * a grid with `cell` in one cell.
   */
  async expectSpreadsheetPreview(title: string, cell: string): Promise<void> {
    await this.publishedFileCard(title).click();
    const preview = this.publishedFilePreview(title);
    await expect(
      preview.getByRole("cell", { name: cell, exact: true })
    ).toBeVisible();
  }

  /**
   * Opens a reply card's PDF in the right panel, checks that its first page
   * draws, and pages to its last page.
   */
  async expectPdfPreview(title: string, pageCount: number): Promise<void> {
    await this.publishedFileCard(title).click();
    const preview = this.publishedFilePreview(title);
    const controls = preview.getByRole("toolbar", { name: "PDF controls" });
    await expect(controls).toContainText(`1 / ${pageCount}`);
    await expect(
      preview.getByRole("region", { name: "Page 1 preview" }).locator("canvas")
    ).toBeVisible();
    for (let page = 2; page <= pageCount; page++) {
      await controls.getByRole("button", { name: "Next page" }).click();
      await expect(controls).toContainText(`${page} / ${pageCount}`);
    }
    await expect(
      controls.getByRole("button", { name: "Next page" })
    ).toBeDisabled();
    await expect(this.rightPanelDownload).toBeVisible();
  }

  /** Checks that the right panel's resize handle is the top element at its center. */
  async expectResizeHandleOnTop(): Promise<void> {
    const handle = this.rightPanelResizeHandle();
    await expect(handle).toBeVisible();
    await expect
      .poll(async () => {
        const box = await handle.boundingBox();
        if (!box) return null;
        return this.page.evaluate(
          ({ x, y }) => document.elementFromPoint(x, y)?.getAttribute("role"),
          { x: box.x + box.width / 2, y: box.y + box.height / 2 }
        );
      })
      .toBe("separator");
  }

  /** The Sources tab's list in the right panel. */
  sourcesPanel(): Locator {
    return this.page.getByRole("tabpanel", { name: "Sources" });
  }

  /** An answer's regenerate button. It shows where the answer has a question to resend. */
  regenerateButton(index = 0): Locator {
    return this.aiMessage(index).getByTestId("AgentMessage/regenerate");
  }

  /** Regenerates an answer with the model selected in the input bar. */
  async regenerateAnswer(index = 0): Promise<void> {
    await this.aiMessage(index).hover();
    await this.regenerateButton(index).click();
  }

  /** The button over the composer that returns to the end of the chat. It
   * names why to return when there is a reason. */
  jumpToLatestButton(
    reason: "New answer" | "Question waiting" | "Approval needed"
  ): Locator {
    return this.page.getByRole("button", { name: reason, exact: true });
  }

  /** Adds a model to the row, so the next message asks each model. */
  async addModel(modelName: string): Promise<void> {
    await this.page.getByRole("button", { name: "Add Model" }).click();
    await this.modelSearchInput.fill(modelName);
    await this.modelOption(modelName).first().click();
    await expect(this.modelPill(modelName)).toBeVisible();
  }

  /** The buttons that prefer one answer of a multi-model turn. */
  selectResponseButtons(): Locator {
    return this.scrollContainer.getByRole("button", {
      name: "Select This Response",
    });
  }

  /** Opens an answer's sources in the right panel from its toolbar. */
  async openSources(index = 0): Promise<void> {
    await this.aiMessage(index)
      .getByTestId("AgentMessage/footer")
      .getByRole("button", { name: "Sources" })
      .click();
  }

  /** Opens a row of the Sources list, by its title. */
  async openSource(title: string): Promise<void> {
    await this.sourcesPanel().getByRole("button", { name: title }).click();
  }

  /** A tab of the right panel's tab strip, by its label. */
  rightPanelTab(label: string): Locator {
    return this.page.getByRole("tab", { name: label, exact: true });
  }

  rightPanelTabStrip(): Locator {
    return this.page.getByRole("tablist", { name: "Output tabs" });
  }

  /** Checks the right panel's tabs, in order, by name. */
  async expectRightPanelTabs(labels: string[]): Promise<void> {
    await expect(this.rightPanelTabStrip().getByRole("tab")).toHaveText(labels);
  }

  /** The tab strip's scroll offset, in pixels. */
  async rightPanelTabsScrollLeft(): Promise<number> {
    return this.rightPanelTabStrip().evaluate((strip) => strip.scrollLeft);
  }

  /** Sends one touch, from `from` through `to`, with Chrome's input events. */
  private async touchDrag(
    from: { x: number; y: number },
    to: { x: number; y: number },
    whileHeld?: () => Promise<void>
  ): Promise<void> {
    const cdp = await this.page.context().newCDPSession(this.page);
    await cdp.send("Input.dispatchTouchEvent", {
      type: "touchStart",
      touchPoints: [from],
    });
    await whileHeld?.();
    for (let step = 1; step <= 10; step++) {
      await cdp.send("Input.dispatchTouchEvent", {
        type: "touchMove",
        touchPoints: [
          {
            x: from.x + ((to.x - from.x) * step) / 10,
            y: from.y + ((to.y - from.y) * step) / 10,
          },
        ],
      });
    }
    await cdp.send("Input.dispatchTouchEvent", {
      type: "touchEnd",
      touchPoints: [],
    });
    await cdp.detach();
  }

  private async center(locator: Locator): Promise<{ x: number; y: number }> {
    const box = await locator.boundingBox();
    if (!box) throw new Error("The element has no box");
    return { x: box.x + box.width / 2, y: box.y + box.height / 2 };
  }

  /** Swipes a finger across the tab strip, `distance` pixels to the right. */
  async swipeRightPanelTabs(distance: number): Promise<void> {
    const from = await this.center(this.rightPanelTabStrip());
    await this.touchDrag(from, { x: from.x + distance, y: from.y });
  }

  /** Presses and holds a tab until it lifts, then drags it onto `target`. */
  async holdAndDragRightPanelTab(label: string, target: string): Promise<void> {
    const tab = this.rightPanelTab(label);
    await this.touchDrag(
      await this.center(tab),
      await this.center(this.rightPanelTab(target)),
      () =>
        expect(
          this.rightPanelTabStrip().locator('[role="presentation"]', {
            has: tab,
          })
        ).toHaveClass(/shadow-md/)
    );
  }

  /** Drags a tab onto `target` with the mouse. */
  async mouseDragRightPanelTab(label: string, target: string): Promise<void> {
    const from = await this.center(this.rightPanelTab(label));
    const to = await this.center(this.rightPanelTab(target));
    await this.page.mouse.move(from.x, from.y);
    await this.page.mouse.down();
    await this.page.mouse.move(to.x, to.y, { steps: 10 });
    await this.page.mouse.up();
  }

  /**
   * Opens a reply card's file in the right panel, in its own tab, and checks
   * that the preview shows the text. Escape closes the file's tab, back on
   * the Files list, then closes the panel.
   */
  async expectPublishedFilePreview(
    title: string,
    text: string,
    index = 0
  ): Promise<void> {
    await this.publishedFileCard(title, index).click();
    const preview = this.publishedFilePreview(title);
    await expect(preview).toContainText(text);
    await expect(this.rightPanelTab(title)).toHaveAttribute(
      "aria-selected",
      "true"
    );
    await expect(this.rightPanelDownload).toBeVisible();
    await expect(this.page.getByRole("dialog")).toHaveCount(0);
    await this.page.keyboard.press("Escape");
    await expect(preview).toBeHidden();
    await expect(this.publishedFilesPanelCards().first()).toBeVisible();
    await this.page.keyboard.press("Escape");
    await expect(this.publishedFilesPanel).toBeHidden();
  }

  /** Checks the Files list's text for a chat without files. */
  async expectNoPublishedFiles(): Promise<void> {
    await expect(this.rightPanelTab("Files")).toHaveAttribute(
      "aria-selected",
      "true"
    );
    await expect(
      this.publishedFilesPanel.getByText("This chat has no files yet")
    ).toBeVisible();
  }

  /**
   * The right panel's medium width in pixels, as its resize handle reports
   * it: the width it goes to, not the width drawn now.
   */
  async rightPanelWidth(): Promise<number> {
    return Number(
      await this.rightPanelResizeHandle().getAttribute("aria-valuenow")
    );
  }

  /**
   * Drags the right panel's edge toward the chat by `distance` pixels, in
   * `steps` pointer moves. A negative distance narrows the panel. A
   * `clickCount` of 2 makes the press the second click of a double click.
   */
  async dragRightPanelEdge(
    distance: number,
    { steps = 10, clickCount = 1 }: { steps?: number; clickCount?: number } = {}
  ): Promise<void> {
    const handle = this.rightPanelResizeHandle();
    const width = await this.rightPanelWidth();
    const viewport = this.page.viewportSize();
    if (!viewport) throw new Error("The page has no viewport");
    await expect
      .poll(async () => (await handle.boundingBox())?.x ?? Infinity)
      .toBeLessThan(viewport.width - width + 2);
    const box = await handle.boundingBox();
    if (!box) throw new Error("The resize handle has no box");
    const y = box.y + box.height / 2;
    await this.page.mouse.move(box.x + box.width / 2, y);
    await this.page.mouse.down({ clickCount });
    await this.page.mouse.move(box.x - distance, y, { steps });
    await this.page.mouse.up({ clickCount });
  }

  async expandRightPanel(): Promise<void> {
    await this.page.getByRole("button", { name: "Expand panel" }).click();
    await this.expectRightPanelExpanded(true);
  }

  /** Checks whether the right panel fills the workspace. */
  async expectRightPanelExpanded(expanded: boolean): Promise<void> {
    await expect(
      this.page.getByRole("button", {
        name: expanded ? "Restore panel" : "Expand panel",
      })
    ).toBeVisible();
  }

  /**
   * Waits until the right panel's drawn box is `width` pixels wide (within the
   * handle's rounding), or as wide as the workspace row.
   */
  async expectRightPanelSettled(width: number | "row"): Promise<void> {
    await expect
      .poll(async () => {
        const [frame] = await this.rightPanelFrames(async () => {}, true);
        return Math.abs(
          frame!.width -
            (width === "row" ? frame!.rowEnd - frame!.rowStart : width)
        );
      })
      .toBeLessThanOrEqual(1);
  }

  /**
   * Records the right panel's box, the page's width and the row's box now,
   * then runs `action` and records them on each frame until the panel has
   * moved and then kept still for 10 frames. With `once`, records only the
   * frame before the action.
   */
  async rightPanelFrames(
    action: () => Promise<void>,
    once = false
  ): Promise<PanelFrame[]> {
    await this.page.evaluate((once) => {
      // The panel holds its content in a box of the content's full width.
      const panel = document.querySelector('aside[aria-label="Files"]')
        ?.parentElement?.parentElement;
      const row = panel?.parentElement?.parentElement?.parentElement;
      const pageColumn = document.querySelector("[data-app-page]");
      if (!panel || !row || !pageColumn)
        throw new Error("The panel is not mounted");
      const stillFrames = 10;
      // About 10 seconds: a panel that never moves stops recording
      const maxFrames = 600;
      const recorder = window as unknown as {
        panelFrames: PanelFrame[];
        panelSettled: boolean;
      };
      recorder.panelFrames = [];
      recorder.panelSettled = false;
      const sameBox = (a: PanelFrame, b: PanelFrame) =>
        a.start === b.start &&
        a.end === b.end &&
        a.pageWidth === b.pageWidth &&
        a.rowStart === b.rowStart &&
        a.rowEnd === b.rowEnd;
      const record = () => {
        const box = panel.getBoundingClientRect();
        const rowBox = row.getBoundingClientRect();
        const frames = recorder.panelFrames;
        frames.push({
          start: Math.round(box.left),
          end: Math.round(box.right),
          width: Math.round(box.width),
          pageWidth: Math.round(pageColumn.getBoundingClientRect().width),
          rowStart: Math.round(rowBox.left),
          rowEnd: Math.round(rowBox.right),
        });
        const last = frames[frames.length - 1]!;
        const moved = frames.some((frame) => !sameBox(frame, frames[0]!));
        const still =
          frames.length > stillFrames &&
          frames.slice(-stillFrames).every((frame) => sameBox(frame, last));
        if (once || (moved && still) || frames.length >= maxFrames) {
          recorder.panelSettled = true;
          return;
        }
        requestAnimationFrame(record);
      };
      // The first frame is the box before the action
      record();
    }, once);
    await action();
    await expect
      .poll(
        () =>
          this.page.evaluate(
            () => (window as unknown as { panelSettled: boolean }).panelSettled
          ),
        { timeout: 20000 }
      )
      .toBe(true);
    return this.page.evaluate(
      () => (window as unknown as { panelFrames: PanelFrame[] }).panelFrames
    );
  }

  private rightPanelResizeHandle(): Locator {
    return this.page.getByRole("separator", { name: "Resize panel" });
  }

  /** The tiles of the right panel's Files list, from the top. */
  publishedFilesPanelCards(): Locator {
    return this.publishedFilesPanel
      .getByRole("tabpanel", { name: "Files" })
      .getByRole("button", { name: /^Open / });
  }

  /** Checks a tile of the Files list: the name it shows. */
  async expectPublishedFilesPanelFile(
    index: number,
    { text }: { text: string }
  ): Promise<void> {
    await expect(this.publishedFilesPanelCards().nth(index)).toContainText(
      text
    );
  }

  /** Checks that a Files tile shows its document's published thumbnail. */
  async expectPublishedFilesPanelThumbnail(
    title: string,
    thumbnailFileId: string
  ): Promise<void> {
    const image = this.publishedFilesPanel
      .getByRole("button", { name: `Open ${title}` })
      .locator("img");
    await expect(image).toHaveAttribute(
      "src",
      `/api/chat/file/${thumbnailFileId}`
    );
    await expect
      .poll(() =>
        image.evaluate((element: HTMLImageElement) => element.naturalWidth)
      )
      .toBeGreaterThan(0);
  }

  /**
   * Opens a Files tile's preview in its own tab, checks its text, and closes
   * the file with Escape, back on the tile.
   */
  async expectPublishedFilesPanelPreview(
    index: number,
    title: string,
    text: string
  ): Promise<void> {
    await this.publishedFilesPanelCards().nth(index).click();
    const preview = this.publishedFilePreview(title);
    await expect(preview).toContainText(text);
    await this.page.keyboard.press("Escape");
    await expect(preview).toBeHidden();
    await expect(this.publishedFilesPanelCards().nth(index)).toBeFocused();
  }

  answerText(text: string, index = 0): Locator {
    return this.aiMessage(index).getByText(text, { exact: true });
  }

  /** Clicks an artifact link, named `name`, in the answer at `index`. */
  async clickArtifactLink(name: string, index = 0): Promise<void> {
    await this.aiMessage(index).getByRole("link", { name }).click();
  }

  /** With `skills`, also waits until the composer has the user's chat
   * skills, so that `/` opens the picker at once. */
  async goto(sessionId?: string, { skills = false } = {}): Promise<void> {
    await this.page.goto(sessionId ? `/app?chatId=${sessionId}` : "/app");
    await this.inputBar.textbox.waitFor({ state: "visible", timeout: 15000 });
    if (skills) await this.waitForChatSkills();
  }

  async goBackToSession(sessionId: string): Promise<void> {
    await this.page.goBack();
    await this.page.waitForURL(
      (url) => url.searchParams.get("chatId") === sessionId
    );
  }

  /** Shares the open chat with the organization and opens its shared view,
   *  where the viewer only reads the chat. */
  async openSharedView(): Promise<void> {
    const sessionId = new URL(this.page.url()).searchParams.get("chatId");
    if (!sessionId) throw new Error("No chat is open");
    const shared = await this.page.request.patch(
      `/api/chat/chat-session/${sessionId}`,
      { data: { sharing_status: "public" } }
    );
    expect(shared.ok()).toBe(true);
    await this.page.goto(`/app?sharedChatId=${sessionId}`);
  }

  /** Opens a new chat with an agent and waits until the chat uses it. A
   * message sent sooner goes to the default agent. */
  async gotoAgent(agentId: number, name: string): Promise<void> {
    await this.page.goto(`/app?agentId=${agentId}`);
    await expect(this.agentWelcome).toContainText(name);
  }

  /** With `skills`, also waits until the composer has the user's chat
   * skills, so that `/` opens the picker at once. */
  private get activityButton(): Locator {
    return this.page.getByRole("button", { name: "Activity", exact: true });
  }

  /** Clicks the Activity button. The button leaves when the chat has no more
   * activity, so the click ends early and the caller's retry looks again. */
  private async clickActivityButton(): Promise<void> {
    await this.activityButton.click({ timeout: 2000 });
  }

  /** Opens the activity menu when its button shows and it is closed. The
   * menu also opens by itself, so a caller retries around this. */
  private async showActivityMenu(): Promise<void> {
    if (
      (await this.activityButton.isVisible()) &&
      !(await this.activityPanel.isVisible())
    )
      await this.clickActivityButton();
  }

  /** Closes the activity menu. Open, it covers the top messages of the
   * chat, and their buttons take no click. */
  async hideActivityMenu(): Promise<void> {
    await expect(async () => {
      if (await this.activityPanel.isVisible())
        await this.clickActivityButton();
      await expect(this.activityPanel).toBeHidden({ timeout: 2000 });
    }).toPass({ timeout: 15000 });
  }

  /** The activity menu lists a live agent. A press outside closes the
   * menu, so this opens it first. */
  async expectLiveAgents(): Promise<void> {
    await expect(async () => {
      await this.showActivityMenu();
      await expect(this.stopAgentButtons.first()).toBeVisible({
        timeout: 2000,
      });
    }).toPass({ timeout: 15000 });
  }

  /** The chat has no live agent. A closed menu shows no agent at all, so
   * this reads the open menu, or a chat with no Activity button. */
  async expectNoLiveAgents(): Promise<void> {
    await expect(async () => {
      await this.showActivityMenu();
      // The menu can open by itself just before the click, which then
      // closes it.
      if (await this.activityButton.isVisible())
        await expect(this.activityPanel).toBeVisible({ timeout: 2000 });
      await expect(this.stopAgentButtons).toHaveCount(0, { timeout: 2000 });
    }).toPass({ timeout: 15000 });
  }

  /** Stops one live agent, by its name, from the activity menu. */
  async stopAgent(name: string): Promise<void> {
    await this.activityPanel.getByText(name, { exact: true }).hover();
    await this.activityPanel
      .getByRole("button", { name: `Stop ${name}`, exact: true })
      .click();
  }

  async reload({ skills = false } = {}): Promise<void> {
    await this.page.reload();
    await this.inputBar.textbox.waitFor({ state: "visible", timeout: 15000 });
    if (skills) await this.waitForChatSkills();
  }

  /** The picker reads the skills only on input, so `/` is typed again until
   * it shows a skill. Integrations alone can open it first. The input is left
   * empty. */
  private async waitForChatSkills(): Promise<void> {
    await expect(async () => {
      await this.inputBar.clear();
      await this.inputBar.typeText("/");
      await expect(
        this.inputBar.skillPicker
          .locator('[data-testid^="skill-picker-row-"]')
          .first()
      ).toBeVisible({ timeout: 1000 });
    }).toPass({ timeout: 15000 });
    await this.inputBar.clear();
    await expect(this.inputBar.skillPicker).toBeHidden();
    await expect(this.inputBar.textbox).toHaveText("");
  }

  /** Waits until the chat is placed at its opening position and shown. */
  async waitForScrollReady(): Promise<void> {
    await this.page.locator('[data-scroll-ready="true"]').waitFor();
  }

  /** The latest user message's top, relative to the scroll container's. */
  async latestHumanMessageOffset(): Promise<number> {
    const container = await this.scrollContainer.boundingBox();
    const message = await this.humanMessages.last().boundingBox();
    if (!container || !message) return Number.POSITIVE_INFINITY;
    return message.y - container.y;
  }

  async scrollTo(position: "top" | "bottom"): Promise<void> {
    await this.scrollContainer.evaluate(async (el, pos) => {
      // The chat treats an upward scroll as the user's only after input.
      el.dispatchEvent(new WheelEvent("wheel"));
      el.scrollTo({ top: pos === "top" ? 0 : el.scrollHeight });
      await new Promise<void>((r) => requestAnimationFrame(() => r()));
    }, position);
  }

  async screenshotContainer(name: string): Promise<void> {
    await expect(this.container).toBeVisible();
    if ((await this.scrollContainer.count()) > 0) {
      await this.scrollTo("bottom");
    }
    await expectElementScreenshot(this.container, { name });
  }

  /**
   * Captures two screenshots of the chat container for long-content tests:
   * one scrolled to the top and one scrolled to the bottom. Ensures
   * consistent scroll positions regardless of whether the page was just
   * navigated to (top) or just finished streaming (bottom).
   */
  async screenshotContainerTopAndBottom(name: string): Promise<void> {
    await expect(this.container).toBeVisible();

    await this.scrollTo("top");
    await expectElementScreenshot(this.container, { name: `${name}-top` });

    await this.scrollTo("bottom");
    await expectElementScreenshot(this.container, { name: `${name}-bottom` });
  }

  async expectAnswerParagraph(text: string): Promise<void> {
    await expect(
      this.scrollContainer.getByText(text, { exact: true })
    ).toHaveCount(1);
  }

  /** Assert the font the answer text of an AI message renders in. */
  async expectAnswerFont(family: RegExp, index = 0): Promise<void> {
    await expect(
      this.aiMessage(index).locator(".response-text").first()
    ).toHaveCSS("font-family", family);
  }

  async expectAnswerLetterSpacing(spacing: string, index = 0): Promise<void> {
    await expect(
      this.aiMessage(index).locator(".response-text").first()
    ).toHaveCSS("letter-spacing", spacing);
  }

  async expectAnswerHeading(text: string): Promise<void> {
    await expect(
      this.scrollContainer.getByRole("heading", { name: text, exact: true })
    ).toHaveCount(1);
  }

  /** The answer's markdown tables: a code block's lines are a table too,
   * without column headers. */
  private answerTables() {
    return this.aiMessage()
      .getByRole("table")
      .filter({ has: this.page.getByRole("columnheader") });
  }

  async expectAnswerTable(headers: string[], rows: number): Promise<void> {
    const table = this.answerTables();
    await expect(table.getByRole("columnheader")).toHaveText(headers);
    await expect(table.getByRole("row")).toHaveCount(rows);
  }

  /**
   * Where answer table `index` sits: whether its scroll container (the
   * table's parent) overflows, whether that container stays inside the
   * answer, and whether the table's last cell wraps onto several lines.
   */
  private answerTableLayout(index: number) {
    return this.answerTables()
      .nth(index)
      .evaluate((table) => {
        const scroller = table.parentElement!;
        const answer = table.closest("[data-testid='onyx-ai-message']")!;
        const cell = table.querySelector("tbody td:last-child")!;
        return {
          overflows: scroller.scrollWidth > scroller.clientWidth,
          insideAnswer:
            scroller.getBoundingClientRect().right <=
            answer.getBoundingClientRect().right,
          cellWraps:
            cell.getBoundingClientRect().height >
            parseFloat(getComputedStyle(cell).lineHeight) * 1.5,
        };
      });
  }

  /** The table fits the answer column, and its last cell wraps. */
  async expectAnswerTableWraps(index: number): Promise<void> {
    await expect
      .poll(() => this.answerTableLayout(index))
      .toEqual({ overflows: false, insideAnswer: true, cellWraps: true });
  }

  /** The table scrolls sideways inside the answer instead of widening it. */
  async expectAnswerTableScrolls(index: number): Promise<void> {
    await expect
      .poll(() => this.answerTableLayout(index))
      .toMatchObject({ overflows: true, insideAnswer: true });
  }

  /** Hovers the answer table and clicks its copy button. */
  async copyAnswerTable(): Promise<void> {
    const message = this.aiMessage();
    await message.locator(".markdown-table-card").hover();
    await message.getByTestId("markdown-table-copy-button").click();
  }

  /** Needs the clipboard-read permission. */
  async expectClipboardText(text: string): Promise<void> {
    await expect
      .poll(() => this.page.evaluate(() => navigator.clipboard.readText()))
      .toBe(text);
  }

  async expectAnswerListItem(text: string): Promise<void> {
    await expect(
      this.aiMessage().getByRole("listitem").filter({ hasText: text })
    ).toHaveCount(1);
  }

  async copyAnswerHtml(): Promise<string> {
    // Capture the clipboard boundary without depending on the host clipboard.
    await this.page.evaluate(() => {
      sessionStorage.removeItem("test:copied-answer");
      navigator.clipboard.write = async (items) => {
        const [item] = items;
        if (!item) throw new Error("Answer was not copied");
        sessionStorage.setItem(
          "test:copied-answer",
          await (await item.getType("text/html")).text()
        );
      };
    });
    await this.aiMessage().getByTestId("AgentMessage/copy-button").click();
    let html = "";
    await expect
      .poll(async () => {
        html = await this.page.evaluate(
          () => sessionStorage.getItem("test:copied-answer") || ""
        );
        return html;
      })
      .not.toBe("");
    return html;
  }

  /** The id of the open chat session, read from the URL. */
  currentSessionId(): string {
    const sessionId = new URL(this.page.url()).searchParams.get("chatId");
    if (!sessionId) throw new Error("No chat session is open");
    return sessionId;
  }

  /**
   * The composer follows the chat column: 45rem (720px) at reading width, and
   * the 80rem (1280px) wide cap less its 2rem (32px) gutter when wide,
   * centered in the conversation. Needs a window wider than the wide cap.
   */
  async expectChatColumnWidth(width: "reading" | "wide"): Promise<void> {
    // NaN (no box yet) fails every comparison, so the polls keep waiting.
    const composerWidth = expect.poll(
      async () =>
        (await this.inputBar.container.boundingBox())?.width ?? Number.NaN
    );
    if (width === "reading") {
      await composerWidth.toBeLessThanOrEqual(720);
      return;
    }
    await composerWidth.toBeGreaterThan(1200);
    await composerWidth.toBeLessThanOrEqual(1248);
    await expect
      .poll(async () => {
        const composer = await this.inputBar.container.boundingBox();
        const conversation = await this.scrollContainer.boundingBox();
        if (!composer || !conversation) return Number.NaN;
        return Math.abs(
          composer.x +
            composer.width / 2 -
            (conversation.x + conversation.width / 2)
        );
      })
      .toBeLessThanOrEqual(16);
  }

  /**
   * At the end of the chat, the conversation reaches past the composer's
   * bottom, so its scrollbar spans the page, while the latest turn ends above
   * the composer.
   */
  async expectConversationUnderComposer(): Promise<void> {
    await expect
      .poll(async () => {
        const conversation = await this.scrollContainer.boundingBox();
        const composer = await this.composerRow.boundingBox();
        const turn = await this.scrollContainer
          .locator("[data-chat-turn]")
          .last()
          .boundingBox();
        if (!conversation || !composer || !turn) return false;
        return (
          conversation.y + conversation.height >=
            composer.y + composer.height && turn.y + turn.height <= composer.y
        );
      })
      .toBe(true);
  }

  /** The gap from the share button to the panel toggle, or to the open panel. */
  async shareButtonEndGap(panelOpen: boolean): Promise<number> {
    const share = await this.shareMenuButton.boundingBox();
    const end = await (
      panelOpen ? this.publishedFilesPanel : this.rightPanelToggle
    ).boundingBox();
    if (!share || !end) return Number.NaN;
    return end.x - (share.x + share.width);
  }

  async expectCopyButton(): Promise<void> {
    await expect(
      this.aiMessage().getByTestId("AgentMessage/copy-button")
    ).toBeVisible();
  }

  async expectAnswerCode(text: string): Promise<void> {
    await expect(
      this.aiMessage().getByTestId("answer-code-block")
    ).toContainText(text);
  }

  /** Inline citations must fit the text line: no taller than its line height. */
  async expectInlineCitationsFitLine(count: number): Promise<void> {
    const citations = this.aiMessage().locator("p button");
    await expect(citations).toHaveCount(count);
    for (const citation of await citations.all()) {
      await expect
        .poll(() =>
          citation.evaluate((el) => {
            const paragraph = el.closest("p");
            if (!paragraph) return false;
            const lineHeight = parseFloat(
              getComputedStyle(paragraph).lineHeight
            );
            return el.getBoundingClientRect().height <= lineHeight;
          })
        )
        .toBe(true);
    }
  }

  /**
   * Checks a failed answer at message row `row`: it keeps its partial text and
   * shows an error banner, with Regenerate only while it is the latest answer.
   */
  async expectFailedAnswer(
    row: number,
    partialText: string,
    canRegenerate: boolean
  ): Promise<void> {
    const failedRow = this.messageRows.nth(row);
    await expect(failedRow).toContainText(partialText);
    await expect(failedRow.getByTestId("chat-error-banner")).toBeVisible();
    await expect(
      failedRow.getByRole("button", { name: "Retry", exact: true })
    ).toHaveCount(canRegenerate ? 1 : 0);
  }

  async expectRowText(row: number, text: string): Promise<void> {
    await expect(this.messageRows.nth(row)).toContainText(text);
  }

  async expectAnswerAbsent(text: string): Promise<void> {
    await expect(this.scrollContainer).not.toContainText(text);
  }

  /** Waits for the reply to the latest message to finish. */
  async expectLatestReplyComplete(timeout = 30000): Promise<void> {
    // The latest turn is always mounted, whatever the chat's length. A
    // multi-model turn holds several replies; any complete one will do.
    await expect(
      this.messageRows.last().getByTestId("onyx-ai-message").first()
    ).toBeVisible({ timeout });
    // Text sent before the turn settles joins it as pending input.
    await this.inputBar.expectIdle(timeout);
  }

  /**
   * Waits until the open chat's saved messages are these user messages, in
   * order, each with a reply. Reads the server, not the page: the page mounts
   * only the messages near the viewport.
   */
  async expectSavedTurns(userMessages: string[]): Promise<void> {
    await expect
      .poll(
        async () => {
          const chatId = new URL(this.page.url()).searchParams.get("chatId");
          if (!chatId) return null;
          const response = await this.page.request.get(
            `/api/chat/get-chat-session/${chatId}`
          );
          if (!response.ok()) return null;
          const session: { messages: SavedChatMessage[] } =
            await response.json();
          return {
            userMessages: session.messages
              .filter((message) => message.message_type === "user")
              .map((message) => message.message),
            replies: session.messages.filter(
              (message) => message.message_type === "assistant"
            ).length,
          };
        },
        { timeout: 60000 }
      )
      .toEqual({ userMessages, replies: userMessages.length });
  }

  async expectCompleteAnswers(count: number): Promise<void> {
    await expect(this.aiMessages).toHaveCount(count);
    await expect(this.inputBar.container).toHaveAttribute(
      "data-accepts-send",
      "true"
    );
    await expect(this.inputBar.sendButton).toBeDisabled();
  }

  /** Opens the run card and checks one completed step of the tool that
   * shows `output`. The step's body is a code panel with the request and
   * the response, so the output is matched as text. */
  async expectCustomToolResult(
    name: string,
    output: string | readonly string[]
  ): Promise<void> {
    // A long run folds its steps into a card whose button is named for the
    // step count; a short run shows each step as its own card.
    const fold = this.scrollContainer
      .getByRole("button", { name: /^\d+ steps?$/ })
      .first();
    if (
      (await fold.count()) > 0 &&
      (await fold.getAttribute("aria-expanded")) === "false"
    ) {
      await fold.click();
    }
    // A step of an integration names it after the tool: "Executed x in Y".
    const escaped = name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const status = this.scrollContainer
      .getByText(new RegExp(`^Executed ${escaped}( in .+)?$`))
      .first();
    await expect(status).toBeVisible();
    await status.click();
    if (typeof output === "string") {
      await expect(
        this.scrollContainer.getByText(output).first()
      ).toBeVisible();
      return;
    }
    for (const field of output) {
      await expect(
        this.scrollContainer.getByText(field, { exact: true }).first()
      ).toBeVisible();
    }
  }

  async startIncognito(): Promise<void> {
    await this.page
      .getByRole("button", { name: "Start incognito chat" })
      .click();
    await expect(this.page.getByTestId("incognito-intro")).toBeVisible();
  }

  async openShareMenu(): Promise<void> {
    await this.shareMenuButton.click();
    await expect(this.shareMenu).toBeVisible();
  }

  async openShareModal(): Promise<void> {
    await this.openShareMenu();
    await this.shareMenu
      .getByRole("menuitem", { name: "Share", exact: true })
      .click();
    await expect(this.shareDialog.dialog).toBeVisible();
  }

  /** Picks an export row of the share menu and returns the download. */
  async exportFromShareMenu(
    format: "Markdown" | "Plain Text"
  ): Promise<Download> {
    await this.openShareMenu();
    const download = this.page.waitForEvent("download");
    await this.shareMenu
      .getByRole("menuitem", { name: `Export as ${format}` })
      .click();
    return download;
  }

  async expectIncognito(): Promise<void> {
    await expect(this.page.getByTestId("incognito-chat-pill")).toBeVisible();
    await expect(this.shareMenuButton).toHaveCount(0);
    await expect(this.page.getByTestId("AgentMessage/like-button")).toHaveCount(
      0
    );
  }

  async exitIncognito(): Promise<void> {
    await this.page
      .getByRole("button", { name: "Exit incognito chat" })
      .click();
    await expect(this.page.getByTestId("incognito-chat-pill")).toHaveCount(0);
    await this.expectNoHumanMessages();
  }

  /** Opens a chat from its sidebar row, without a page load. */
  async openSession(sessionId: string): Promise<void> {
    await this.page.locator(`a[href="/app?chatId=${sessionId}"]`).click();
    await this.page.waitForURL(
      (url) => url.searchParams.get("chatId") === sessionId
    );
  }

  async expectNoSessionLink(sessionId: string): Promise<void> {
    await expect(
      this.page.locator(`a[href="/app?chatId=${sessionId}"]`)
    ).toHaveCount(0);
  }

  async expectStopping(): Promise<void> {
    await expect(this.inputBar.sendButton).toBeDisabled();
    await expect(this.inputBar.sendButton).toHaveText("Stopping…");
  }

  async stop(): Promise<void> {
    await this.inputBar.expectEmpty();
    await this.inputBar.sendButton.click();
  }

  modelPill(modelName: string): Locator {
    return this.modelPills.filter({ hasText: modelName });
  }

  async expectModelPill(modelName: string, index = 0): Promise<void> {
    await expect(this.modelPills.nth(index)).toContainText(modelName);
  }

  async expectModelPillNot(modelText: string, index = 0): Promise<void> {
    await expect(this.modelPills.nth(index)).not.toHaveText(modelText);
  }

  /** Waits for the pill to render a name before reading it. */
  async readModelPillText(index = 0): Promise<string> {
    const pill = this.modelPills.nth(index);
    await expect(pill).toHaveText(/\S/);
    return (await pill.innerText()).trim();
  }

  /** Opens the first pill's switch list, filtered by `search` when given, and returns the popover. */
  async openModelList(search?: string): Promise<Locator> {
    await this.modelPills.first().click();
    await expect(this.modelSearchInput).toBeVisible({ timeout: 10000 });
    if (search !== undefined) await this.modelSearchInput.fill(search);
    return this.modelPopover;
  }

  modelOption(modelName: string): Locator {
    return this.modelOptions.filter({ hasText: modelName });
  }

  async closeModelPicker(): Promise<void> {
    await this.page.keyboard.press("Escape");
    await expect(this.modelPopover).toBeHidden();
  }

  /** Searches the model picker for `query`, returns unique trimmed option texts, and closes it. */
  async getModelOptionTexts(query: string): Promise<string[]> {
    if (await this.modelPopover.isVisible()) {
      await this.closeModelPicker();
    }
    await this.openModelList(query);
    const optionTexts = await this.modelPopover
      .getByRole("option")
      .allTextContents();
    await this.closeModelPicker();
    return Array.from(new Set(optionTexts.map((text) => text.trim())));
  }

  /** The settings button shows only while its row is hovered. */
  async openModelSettings(modelName: string): Promise<void> {
    await this.modelPill(modelName).click();
    await this.modelPopover.getByText(modelName, { exact: true }).hover();
    await this.modelPopover
      .getByRole("button", { name: `${modelName} settings`, exact: true })
      .click();
  }

  /** Picks a row of the open list, which closes it, waits for the first pill to show the row's model and returns that name. */
  async chooseModelOption(option: Locator): Promise<string> {
    // A row's first line is its model's display name, the text its pill shows.
    const modelName = (await option.innerText()).split("\n")[0]?.trim() ?? "";
    await option.click();
    await expect(this.modelPopover).toBeHidden();
    await this.expectModelPill(modelName);
    return modelName;
  }

  /** Replaces the first pill's model through its switch list and returns the pill's display name. */
  async switchModel(modelName: string): Promise<string> {
    await this.openModelList(modelName);
    return this.chooseModelOption(this.modelOption(modelName).first());
  }

  async maximizeModelTemperature(modelName: string): Promise<void> {
    await this.openModelSettings(modelName);
    await this.modelPopover.getByRole("slider").first().press("End");
    await this.page.keyboard.press("Escape");
  }

  /** The first message version switcher on the page. */
  messageSwitcher(): Locator {
    return this.page.getByTestId("MessageSwitcher/container").first();
  }

  async selectPreviousVersion(): Promise<void> {
    await this.messageSwitcher().getByRole("button").first().click();
  }

  async selectNextVersion(): Promise<void> {
    await this.messageSwitcher().getByRole("button").last().click();
  }

  async selectPreviousHumanMessage(index = 0): Promise<void> {
    // The message's actions show, and take clicks, only while it is hovered.
    const message = this.humanMessage(index);
    await message.hover();
    await message
      .getByTestId("MessageSwitcher/container")
      .getByRole("button")
      .first()
      .click();
  }

  /** Loads the sent message into the composer for an edit. */
  async startHumanMessageEdit(index = 0): Promise<void> {
    const message = this.humanMessage(index);
    await message.hover();
    await message.getByTestId("HumanMessage/edit-button").click();
    await expect(this.editMessageBanner).toBeVisible();
  }

  async editHumanMessage(text: string, index = 0): Promise<void> {
    await this.startHumanMessageEdit(index);
    await this.inputBar.fill(text);
  }

  async submitHumanMessageEdit(): Promise<void> {
    await this.inputBar.textbox.focus();
    await this.inputBar.send();
    await expect(this.editMessageBanner).toBeHidden();
  }

  async cancelHumanMessageEdit(): Promise<void> {
    await this.editMessageBanner
      .getByRole("button", { name: "Cancel editing message" })
      .click();
    await expect(this.editMessageBanner).toBeHidden();
  }

  async expectHumanMessage(text: string, index = 0): Promise<void> {
    await expect(this.humanMessage(index)).toContainText(text);
  }

  /** A bubble of the user's message that holds `text`, at any position. */
  async expectHumanMessageBubble(
    text: string,
    timeout?: number
  ): Promise<void> {
    await expect(
      this.humanMessageBubbles.filter({ hasText: text })
    ).toBeVisible({ timeout });
  }

  /** The skill chips of question bubble `index`, counting the bubbles of
   * messages that a running response accepted. */
  skillMentionChips(index = 0): Locator {
    return this.humanMessageBubbles
      .nth(index)
      .locator('[data-testid="mention-chip"][data-mention-type="skill"]');
  }

  async expectNoHumanMessages(): Promise<void> {
    await expect(this.humanMessages).toHaveCount(0);
  }

  async sendUntilUsageLimit(maxTurns: number): Promise<void> {
    for (
      let turn = 0;
      turn < maxTurns && !(await this.usageLimitBanner.isVisible());
      turn++
    ) {
      await this.inputBar.fill(`write a few sentences about topic ${turn}`);
      await this.inputBar.send();
      await Promise.race([
        this.usageLimitBanner
          .waitFor({ state: "visible", timeout: 45_000 })
          .catch(() => {}),
        this.aiMessage(turn)
          .waitFor({ state: "visible", timeout: 45_000 })
          .catch(() => {}),
      ]);
    }
  }

  async expectAccountUsageLimit(): Promise<void> {
    await expect(this.usageLimitBanner).toBeVisible();
    await expect(onScreen(this.page.getByText(/your account/i))).toBeVisible();
  }
}
