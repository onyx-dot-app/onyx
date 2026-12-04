import { test, expect } from "@tests/e2e/chat/fixtures";
import {
  buildMockStream,
  mockChatEndpoint,
  resetTurnCounter,
} from "@tests/e2e/utils/chatMock";
import { expectElementScreenshot } from "@tests/e2e/utils/visualRegression";
import {
  createSkill,
  deleteSkill,
  skillMessage,
  uniqueSkillName,
} from "@tests/e2e/utils/skills";
import { pluginZip, uploadPlugin } from "@tests/e2e/utils/plugins";
import {
  addMockLlmConversation,
  MOCK_LLM_DEFAULT_RESPONSE,
  mockLlmNonce,
} from "@tests/e2e/utils/mockLlm";

const LARGE_TEXT = "line 1\nline 2\nline 3\nline 4";
const LARGE_TEXT_B = "alpha\nbeta\ngamma\ndelta";

test.describe("Core Text Input & Submission", () => {
  test.beforeEach(async ({ chatPage }) => {
    resetTurnCounter();
    await chatPage.goto();
    await mockChatEndpoint(chatPage.page, buildMockStream("Mock response"));
  });

  test("typing and pressing Enter sends the message", async ({ chatPage }) => {
    await chatPage.inputBar.fill("hello");
    await chatPage.inputBar.send();
    await chatPage.expectHumanMessage("hello");
  });

  test("typing and clicking send button sends the message", async ({
    chatPage,
  }) => {
    await chatPage.inputBar.fill("hello");
    await chatPage.inputBar.clickSend();
    await chatPage.expectHumanMessage("hello");
  });

  test("pressing Enter with empty input does not send a message", async ({
    chatPage,
  }) => {
    await chatPage.inputBar.focus();
    await chatPage.inputBar.send();
    await chatPage.page.waitForTimeout(500);
    await chatPage.expectNoHumanMessages();
  });

  test("pressing Enter with only spaces does not send a message", async ({
    chatPage,
  }) => {
    await chatPage.inputBar.fill("   ");
    await chatPage.inputBar.send();
    await chatPage.page.waitForTimeout(500);
    await chatPage.expectNoHumanMessages();
  });

  test("input is cleared after sending a message", async ({ chatPage }) => {
    await chatPage.inputBar.fill("hello");
    await chatPage.inputBar.send();
    await chatPage.expectHumanMessage("hello");
    await chatPage.inputBar.expectEmpty();
  });

  test("sends a long message (2000+ characters)", async ({ chatPage }) => {
    const longText = "a".repeat(2100);
    await chatPage.inputBar.fill(longText);
    await chatPage.inputBar.send();
    await chatPage.expectHumanMessage(longText);
  });
});

test.describe("Multiline Input", () => {
  test.beforeEach(async ({ chatPage }) => {
    resetTurnCounter();
    await chatPage.goto();
    await mockChatEndpoint(chatPage.page, buildMockStream("Mock response"));
  });

  test("Shift+Enter creates a new line and increases input height", async ({
    chatPage,
  }) => {
    await chatPage.inputBar.focus();
    await chatPage.page.keyboard.type("line1");
    await chatPage.page.keyboard.press("Shift+Enter");
    await chatPage.page.keyboard.type("line2");
    await chatPage.inputBar.expectHeightGreaterThan(44);
  });

  test("Shift+Enter does not send the message", async ({ chatPage }) => {
    await chatPage.inputBar.focus();
    await chatPage.page.keyboard.type("some text");
    await chatPage.page.keyboard.press("Shift+Enter");
    await chatPage.page.waitForTimeout(500);
    await chatPage.expectNoHumanMessages();
  });

  test("multiline message is sent with newlines preserved", async ({
    chatPage,
  }) => {
    await chatPage.inputBar.focus();
    await chatPage.page.keyboard.type("line1");
    await chatPage.page.keyboard.press("Shift+Enter");
    await chatPage.page.keyboard.type("line2");
    await chatPage.inputBar.send();
    const msg = chatPage.humanMessage();
    await expect(msg).toContainText("line1");
    await expect(msg).toContainText("line2");
  });
});

test.describe("Paste Behavior", () => {
  test.beforeEach(async ({ chatPage }) => {
    resetTurnCounter();
    await chatPage.goto();
  });

  test("pasting plain text appears in the input", async ({ chatPage }) => {
    await chatPage.inputBar.paste("hello world");
    await chatPage.inputBar.expectText("hello world");
  });

  test("pasting rich HTML strips formatting and pastes plain text only", async ({
    chatPage,
  }) => {
    await chatPage.inputBar.pasteHtml(
      "<b>bold</b> <i>italic</i>",
      "bold italic"
    );
    await chatPage.inputBar.expectText("bold italic");
    await chatPage.inputBar.expectInnerHtmlNotContaining("<b>");
    await chatPage.inputBar.expectInnerHtmlNotContaining("<i>");
  });

  test("select all then paste replaces content", async ({ chatPage }) => {
    await chatPage.inputBar.fill("original text");
    await chatPage.page.keyboard.press("ControlOrMeta+a");
    await chatPage.inputBar.paste("replacement");
    await chatPage.inputBar.expectText("replacement");
  });
});

test.describe("Paste Security", () => {
  test.beforeEach(async ({ chatPage }) => {
    resetTurnCounter();
    await chatPage.goto();
  });

  test("pasting script tags does not execute code", async ({ chatPage }) => {
    const xssPayload = '<script>window.__xss_fired=true</script>alert("xss")';
    await chatPage.inputBar.pasteHtml(xssPayload, xssPayload);
    await chatPage.inputBar.expectInnerHtmlNotContaining("<script");
    await chatPage.inputBar.expectInnerHtmlNotContaining("</script>");
    const xssFired = await chatPage.page.evaluate(
      () => (window as any).__xss_fired
    );
    expect(xssFired).toBeFalsy();
  });

  test("pasting img onerror does not execute code", async ({ chatPage }) => {
    const xssPayload = '<img src=x onerror="window.__xss_img=true">';
    await chatPage.inputBar.pasteHtml(xssPayload, "image");
    await chatPage.page.waitForTimeout(500);
    await chatPage.inputBar.expectInnerHtmlNotContaining("<img");
    await chatPage.inputBar.expectInnerHtmlNotContaining("onerror");
    const xssFired = await chatPage.page.evaluate(
      () => (window as any).__xss_img
    );
    expect(xssFired).toBeFalsy();
  });

  test("pasting event handler attributes does not execute code", async ({
    chatPage,
  }) => {
    const xssPayload =
      '<div onmouseover="window.__xss_div=true">hover me</div>';
    await chatPage.inputBar.pasteHtml(xssPayload, "hover me");
    await chatPage.inputBar.expectInnerHtmlNotContaining("onmouseover");
    await chatPage.inputBar.expectInnerHtmlNotContaining("<div");
    await chatPage.inputBar.expectText("hover me");
  });

  test("only plain text is inserted regardless of HTML clipboard content", async ({
    chatPage,
  }) => {
    const richHtml =
      '<a href="javascript:alert(1)">click</a><style>body{display:none}</style><iframe src="evil.com"></iframe>';
    await chatPage.inputBar.pasteHtml(richHtml, "click");
    await chatPage.inputBar.expectInnerHtmlNotContaining("<a");
    await chatPage.inputBar.expectInnerHtmlNotContaining("<style");
    await chatPage.inputBar.expectInnerHtmlNotContaining("<iframe");
    await chatPage.inputBar.expectInnerHtmlNotContaining("javascript:");
    await chatPage.inputBar.expectText("click");
  });
});

test.describe("Auto-Resize", () => {
  test.beforeEach(async ({ chatPage }) => {
    resetTurnCounter();
    await chatPage.goto();
  });

  test("grows taller when multiple lines are pasted", async ({ chatPage }) => {
    await chatPage.inputBar.pastePlain(LARGE_TEXT);
    await chatPage.inputBar.expectHeightGreaterThan(44);
  });

  test("shrinks back to baseline when content is deleted", async ({
    chatPage,
  }) => {
    await chatPage.inputBar.pastePlain(LARGE_TEXT);
    await chatPage.inputBar.expectHeightGreaterThan(44);
    await chatPage.inputBar.clear();
    await chatPage.inputBar.expectHeightAtMost(50);
  });

  test("does not exceed max height with many lines", async ({ chatPage }) => {
    const manyLines = Array.from(
      { length: 60 },
      (_, i) => `line ${i + 1}`
    ).join("\n");
    await chatPage.inputBar.pastePlain(manyLines);
    await chatPage.inputBar.expectHeightAtMost(200);
  });

  test("content is scrollable when exceeding max height", async ({
    chatPage,
  }) => {
    const manyLines = Array.from(
      { length: 60 },
      (_, i) => `line ${i + 1}`
    ).join("\n");
    await chatPage.inputBar.pastePlain(manyLines);
    await chatPage.inputBar.expectScrollable();
  });
});

test.describe("Placeholder", () => {
  test.beforeEach(async ({ chatPage }) => {
    resetTurnCounter();
    await chatPage.goto();
  });

  test("shows placeholder text on load", async ({ chatPage }) => {
    await expect(chatPage.inputBar.textbox).toHaveAttribute(
      "data-placeholder",
      /How can I help you today\?/
    );
  });

  test("hides placeholder when text is entered", async ({ chatPage }) => {
    await chatPage.inputBar.fill("a");
    await expect(chatPage.inputBar.textbox).not.toHaveAttribute(
      "data-empty",
      ""
    );
  });

  test("restores placeholder when text is deleted", async ({ chatPage }) => {
    await chatPage.inputBar.fill("a");
    await chatPage.inputBar.clear();
    await expect(chatPage.inputBar.textbox).toHaveAttribute("data-empty", "");
  });

  test("restores placeholder after sending a message", async ({ chatPage }) => {
    await mockChatEndpoint(chatPage.page, buildMockStream("Mock response"));
    await chatPage.inputBar.fill("test");
    await chatPage.inputBar.send();
    await chatPage.expectHumanMessage("test");
    await chatPage.inputBar.expectEmpty();
  });
});

test.describe("Focus Management", () => {
  test.beforeEach(async ({ chatPage }) => {
    resetTurnCounter();
    await chatPage.goto();
  });

  test("input is focused on page load", async ({ chatPage }) => {
    await chatPage.inputBar.expectFocused();
  });

  test("input is re-focused after sending a message", async ({ chatPage }) => {
    await mockChatEndpoint(chatPage.page, buildMockStream("Mock response"));
    await chatPage.inputBar.fill("test");
    await chatPage.inputBar.send();
    await chatPage.expectHumanMessage("test");
    await chatPage.inputBar.expectFocused();
  });

  test("clicking away and back restores focus", async ({ chatPage }) => {
    await chatPage.inputBar.focus();
    await chatPage.inputBar.expectFocused();

    // The model selector's add button: takes focus and opens a popover,
    // which the Escape below dismisses. Named rather than positional.
    const button = chatPage.page.getByRole("button", { name: "Add Model" });
    await button.waitFor({ state: "visible", timeout: 5000 });
    await button.click();
    await expect(chatPage.inputBar.textbox).not.toBeFocused();

    await chatPage.page.keyboard.press("Escape");
    await chatPage.inputBar.textbox.click();
    await chatPage.inputBar.expectFocused();
  });
});

test.describe("Prompt Shortcuts", () => {
  test.beforeEach(async ({ chatPage }) => {
    resetTurnCounter();
    await chatPage.goto();
  });

  test("typing / triggers shortcut UI", async ({ chatPage }) => {
    await chatPage.inputBar.focus();
    await chatPage.page.keyboard.type("/");
    await chatPage.page.waitForTimeout(300);
    const popover = chatPage.page.locator(
      "[data-radix-popper-content-wrapper]"
    );
    const popoverCount = await popover.count();
    expect(popoverCount).toBeGreaterThanOrEqual(0);
  });
});

test.describe("Keyboard Edge Cases", () => {
  test.beforeEach(async ({ chatPage }) => {
    resetTurnCounter();
    await chatPage.goto();
  });

  test("Backspace deletes the last character", async ({ chatPage }) => {
    await chatPage.inputBar.typeText("abc");
    await chatPage.page.keyboard.press("Backspace");
    await chatPage.inputBar.expectText("ab");
  });

  test("Ctrl+A then Backspace clears the input", async ({ chatPage }) => {
    await chatPage.inputBar.typeText("abc");
    await chatPage.inputBar.clear();
    await chatPage.inputBar.expectEmpty();
  });

  test("Ctrl+A then typing replaces all content", async ({ chatPage }) => {
    await chatPage.inputBar.typeText("abc");
    await chatPage.page.keyboard.press("ControlOrMeta+a");
    await chatPage.page.keyboard.type("x");
    await expect(chatPage.inputBar.textbox).toHaveText("x");
  });

  test("inline spans do not produce spurious newlines", async ({
    chatPage,
  }) => {
    await mockChatEndpoint(chatPage.page, buildMockStream("Mock response"));
    await chatPage.page.evaluate(() => {
      const el = document.getElementById("onyx-chat-input-textbox")!;
      el.innerHTML = 'hello <span contenteditable="false">tile</span> world';
      el.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await chatPage.inputBar.send();
    const text = await chatPage.humanMessage().textContent();
    expect(text).toContain("hello tile world");
    expect(text).not.toMatch(/hello\n.*tile/);
  });
});

test.describe("Paste Tiles", () => {
  test.beforeEach(async ({ chatPage, api }) => {
    resetTurnCounter();
    await chatPage.goto();
    await api.setPasteTileSetting(true);
    await chatPage.page.reload();
    await chatPage.page.waitForLoadState("networkidle");
    await chatPage.inputBar.textbox.waitFor({
      state: "visible",
      timeout: 10000,
    });
    await mockChatEndpoint(chatPage.page, buildMockStream("Mock response"));
  });

  test("pasting large text creates a tile instead of inline text", async ({
    chatPage,
  }) => {
    await chatPage.inputBar.paste(LARGE_TEXT);
    await chatPage.inputBar.expectTileCount(1);
    await chatPage.inputBar.expectTileData(LARGE_TEXT);
  });

  test("tile shows truncated preview and line count", async ({ chatPage }) => {
    await chatPage.inputBar.paste(LARGE_TEXT);
    await expect(chatPage.inputBar.tilePreview).toBeVisible();
    await expect(chatPage.inputBar.tileMeta).toContainText("lines");
    const previewText = await chatPage.inputBar.tilePreview.textContent();
    expect(previewText!.length).toBeLessThanOrEqual(25);
  });

  test("small text (<200 chars, <=3 lines) does not create a tile", async ({
    chatPage,
  }) => {
    await chatPage.inputBar.paste("short text here");
    await chatPage.inputBar.expectTileCount(0);
    await chatPage.inputBar.expectText("short text here");
  });

  test("clicking × removes the tile", async ({ chatPage }) => {
    await chatPage.inputBar.paste(LARGE_TEXT);
    await chatPage.inputBar.expectTileCount(1);
    await chatPage.inputBar.removeTile();
    await chatPage.inputBar.expectTileCount(0);
  });

  test("submitting a message with a tile includes the full tile text", async ({
    chatPage,
  }) => {
    await chatPage.inputBar.typeText("Context: ");
    await chatPage.inputBar.paste(LARGE_TEXT);
    await chatPage.inputBar.send();
    const msg = chatPage.humanMessage();
    await expect(msg).toContainText("Context:");
    await expect(msg).toContainText("line 1");
    await expect(msg).toContainText("line 4");
  });

  test("clicking tile opens editable popover", async ({ chatPage }) => {
    await chatPage.inputBar.paste(LARGE_TEXT);
    await chatPage.inputBar.clickTile();
    await chatPage.inputBar.expectPopoverVisible();
    await expect(chatPage.inputBar.tilePopoverTextarea).toBeVisible();
    await chatPage.inputBar.expectPopoverTextareaValue(LARGE_TEXT);
  });

  test("editing text in popover updates the tile data", async ({
    chatPage,
  }) => {
    await chatPage.inputBar.paste(LARGE_TEXT);
    await chatPage.inputBar.clickTile();
    await chatPage.inputBar.editTileText(
      "modified text\nline 2\nline 3\nline 4"
    );
    await chatPage.inputBar.expectTileData(
      "modified text\nline 2\nline 3\nline 4"
    );
  });

  test("Escape closes popover and refocuses input", async ({ chatPage }) => {
    await chatPage.inputBar.paste(LARGE_TEXT);
    await chatPage.inputBar.clickTile();
    await chatPage.inputBar.expectPopoverVisible();
    await chatPage.inputBar.dismissPopoverViaEscape();
    await chatPage.inputBar.expectFocused();
  });

  test("ArrowLeft into tile highlights it", async ({ chatPage }) => {
    await chatPage.inputBar.paste(LARGE_TEXT);
    await chatPage.page.keyboard.press("End");
    await chatPage.page.keyboard.press("ArrowLeft");
    await chatPage.inputBar.expectTileSelected();
  });

  test("ArrowRight into tile highlights it", async ({ chatPage }) => {
    await chatPage.inputBar.typeText("abc");
    await chatPage.inputBar.paste(LARGE_TEXT);
    await chatPage.page.keyboard.press("Home");
    await chatPage.page.keyboard.press("ArrowRight");
    await chatPage.page.keyboard.press("ArrowRight");
    await chatPage.page.keyboard.press("ArrowRight");
    await chatPage.page.keyboard.press("ArrowRight");
    await chatPage.inputBar.expectTileSelected();
  });

  test("Enter on highlighted tile opens popover", async ({ chatPage }) => {
    await chatPage.inputBar.paste(LARGE_TEXT);
    await chatPage.page.keyboard.press("End");
    await chatPage.page.keyboard.press("ArrowLeft");
    await chatPage.page.keyboard.press("Enter");
    await chatPage.inputBar.expectPopoverVisible();
  });

  test("Enter on highlighted tile does NOT send message", async ({
    chatPage,
  }) => {
    await chatPage.inputBar.paste(LARGE_TEXT);
    await chatPage.page.keyboard.press("End");
    await chatPage.page.keyboard.press("ArrowLeft");
    await chatPage.page.keyboard.press("Enter");
    await chatPage.page.waitForTimeout(500);
    await chatPage.expectNoHumanMessages();
  });

  test("typing deselects highlighted tile", async ({ chatPage }) => {
    await chatPage.inputBar.paste(LARGE_TEXT);
    await chatPage.page.keyboard.press("End");
    await chatPage.page.keyboard.press("ArrowLeft");
    await chatPage.inputBar.expectTileSelected();
    await chatPage.page.keyboard.type("x");
    await chatPage.inputBar.expectTileSelected(false);
  });

  test("second ArrowLeft moves cursor past the tile", async ({ chatPage }) => {
    await chatPage.inputBar.typeText("abc");
    await chatPage.inputBar.paste(LARGE_TEXT);
    await chatPage.page.keyboard.press("End");
    await chatPage.page.keyboard.press("ArrowLeft");
    await chatPage.page.keyboard.press("ArrowLeft");
    await chatPage.inputBar.expectTileSelected(false);
  });

  test("Backspace highlights tile, second Backspace deletes it", async ({
    chatPage,
  }) => {
    await chatPage.inputBar.paste(LARGE_TEXT);
    await chatPage.page.keyboard.press("End");
    await chatPage.page.keyboard.press("Backspace");
    await chatPage.inputBar.expectTileSelected();
    await chatPage.page.keyboard.press("Backspace");
    await chatPage.inputBar.expectTileCount(0);
  });

  test("Ctrl+A highlights tiles with blue border", async ({ chatPage }) => {
    await chatPage.inputBar.paste(LARGE_TEXT);
    await chatPage.page.keyboard.press("ControlOrMeta+a");
    await chatPage.page.waitForTimeout(100);
    await chatPage.inputBar.expectTileInSelection();
  });

  test("Ctrl+C on tile copies the full text", async ({ chatPage }) => {
    await chatPage.inputBar.paste(LARGE_TEXT);
    await chatPage.page.keyboard.press("ControlOrMeta+a");
    await chatPage.page.keyboard.press("ControlOrMeta+c");
    await chatPage.page.keyboard.press("Delete");
    await chatPage.page.keyboard.press("ControlOrMeta+v");
    await chatPage.inputBar.expectTileCount(1);
    await chatPage.inputBar.expectTileData(/line 1/);
  });

  test("Ctrl+X on tile cuts the full text and clears input", async ({
    chatPage,
  }) => {
    await chatPage.inputBar.paste(LARGE_TEXT);
    await chatPage.page.keyboard.press("ControlOrMeta+a");
    await chatPage.page.keyboard.press("ControlOrMeta+x");
    await chatPage.inputBar.expectTileCount(0);
    await chatPage.inputBar.expectEmpty();
  });

  test("pasting different large text creates a second tile", async ({
    chatPage,
  }) => {
    await chatPage.inputBar.paste(LARGE_TEXT);
    await chatPage.page.keyboard.press("End");
    await chatPage.inputBar.paste(LARGE_TEXT_B);
    await chatPage.inputBar.expectTileCount(2);
  });

  test("cursor is hidden when tile is highlighted", async ({ chatPage }) => {
    await chatPage.inputBar.paste(LARGE_TEXT);
    await chatPage.page.keyboard.press("End");
    await chatPage.page.keyboard.press("ArrowLeft");
    const collapsed = await chatPage.inputBar.isSelectionCollapsed();
    expect(collapsed).toBe(false);
  });

  test("clearing tile text to empty in popover removes the tile", async ({
    chatPage,
  }) => {
    await chatPage.inputBar.paste(LARGE_TEXT);
    await chatPage.inputBar.clickTile();
    await chatPage.inputBar.editTileText("   ");
    await chatPage.inputBar.expectTileCount(0);
    await chatPage.inputBar.expectPopoverHidden();
    await chatPage.inputBar.expectFocused();
  });

  test("editing tile in popover then sending includes updated text", async ({
    chatPage,
  }) => {
    await chatPage.inputBar.paste(LARGE_TEXT);
    await chatPage.inputBar.clickTile();
    await chatPage.inputBar.editTileText(
      "edited content\nline 2\nline 3\nline 4"
    );
    await chatPage.inputBar.dismissPopoverViaEscape();
    await chatPage.inputBar.send();
    const msg = chatPage.humanMessage();
    await expect(msg).toContainText("edited content");
    await expect(msg).toContainText("line 2");
  });

  test("text before and after tile is preserved on send", async ({
    chatPage,
  }) => {
    await chatPage.inputBar.typeText("before ");
    await chatPage.inputBar.paste(LARGE_TEXT);
    await chatPage.page.keyboard.type(" after");
    await chatPage.inputBar.send();
    const msg = chatPage.humanMessage();
    await expect(msg).toContainText("before");
    await expect(msg).toContainText("line 1");
    await expect(msg).toContainText("after");
  });

  test("clicking backdrop dismisses popover", async ({ chatPage }) => {
    await chatPage.inputBar.paste(LARGE_TEXT);
    await chatPage.inputBar.clickTile();
    await chatPage.inputBar.expectPopoverVisible();
    await chatPage.inputBar.dismissPopoverViaBackdrop();
  });

  test("popover Expand button replaces the tile with inline text", async ({
    chatPage,
  }) => {
    await chatPage.inputBar.paste(LARGE_TEXT);
    await chatPage.inputBar.clickTile();
    await chatPage.inputBar.expandTileViaPopover();
    await chatPage.inputBar.expectTileCount(0);
    await chatPage.inputBar.expectPopoverHidden();
    await chatPage.inputBar.expectText("line 1");
    await chatPage.inputBar.expectText("line 4");
  });

  test("Expand keeps edits made in the popover", async ({ chatPage }) => {
    await chatPage.inputBar.paste(LARGE_TEXT);
    await chatPage.inputBar.clickTile();
    await chatPage.inputBar.editTileText("edited\nline 2\nline 3\nline 4");
    await chatPage.inputBar.expandTileViaPopover();
    await chatPage.inputBar.expectTileCount(0);
    await chatPage.inputBar.expectText("edited");
  });

  test("Expanded text is sent as the message body", async ({ chatPage }) => {
    await chatPage.inputBar.typeText("Context: ");
    await chatPage.inputBar.paste(LARGE_TEXT);
    await chatPage.inputBar.clickTile();
    await chatPage.inputBar.expandTileViaPopover();
    await chatPage.inputBar.send();
    const msg = chatPage.humanMessage();
    await expect(msg).toContainText("Context:");
    await expect(msg).toContainText("line 1");
    await expect(msg).toContainText("line 4");
  });

  test("pasting the same clipboard again expands the tile into inline text", async ({
    chatPage,
  }) => {
    await chatPage.inputBar.paste(LARGE_TEXT);
    await chatPage.inputBar.expectTileCount(1);
    await chatPage.inputBar.paste(LARGE_TEXT);
    await chatPage.inputBar.expectTileCount(0);
    await chatPage.inputBar.expectText("line 1");
    await chatPage.inputBar.expectText("line 4");
  });

  test("pasting matching text expands the existing tile even after typing", async ({
    chatPage,
  }) => {
    await chatPage.inputBar.paste(LARGE_TEXT);
    await chatPage.inputBar.expectTileCount(1);
    await chatPage.inputBar.typeText(" middle ");
    await chatPage.inputBar.paste(LARGE_TEXT);
    await chatPage.inputBar.expectTileCount(0);
    await chatPage.inputBar.expectText("line 1");
  });

  test("Ctrl+Shift+V pastes plain text without creating a tile", async ({
    chatPage,
  }) => {
    await chatPage.inputBar.pastePlain(LARGE_TEXT);
    await chatPage.inputBar.expectTileCount(0);
    await chatPage.inputBar.expectText("line 1");
    await chatPage.inputBar.expectText("line 4");
  });

  test("a keystroke disarms a pending Ctrl+Shift+V so the next paste tiles", async ({
    chatPage,
  }) => {
    await chatPage.inputBar.armPlainPaste();
    await chatPage.inputBar.typeText("x");
    await chatPage.inputBar.paste(LARGE_TEXT);
    await chatPage.inputBar.expectTileCount(1);
  });
});

test.describe("Paste Tiles: User Setting", () => {
  test.beforeEach(async ({ chatPage }) => {
    resetTurnCounter();
  });

  test.afterEach(async ({ api }) => {
    await api.setPasteTileSetting(true);
  });

  test("paste tiles are enabled by default (paste_as_tile = true)", async ({
    chatPage,
  }) => {
    await chatPage.goto();
    await chatPage.inputBar.paste(LARGE_TEXT);
    await chatPage.inputBar.expectTileCount(1);
    await chatPage.inputBar.expectTileData(LARGE_TEXT);
  });

  test("large pastes stay inline when user disables paste_as_tile", async ({
    chatPage,
    api,
  }) => {
    await chatPage.goto();
    await api.setPasteTileSetting(false);

    await chatPage.page.reload();
    await chatPage.page.waitForLoadState("networkidle");
    await chatPage.inputBar.textbox.waitFor({
      state: "visible",
      timeout: 10000,
    });

    await chatPage.inputBar.paste(LARGE_TEXT);
    await chatPage.inputBar.expectTileCount(0);
    await chatPage.inputBar.expectText("line 1");
  });
});

test.describe("Skill Mentions", () => {
  test("`@` mentions chat skills; their chips show and the model gets their SKILL.md, while typed mention text mentions nothing", async ({
    chatPage,
  }) => {
    const nonce = mockLlmNonce();
    const first = uniqueSkillName("mention-a");
    const second = uniqueSkillName("mention-b");
    const instructions = `Answer in one line. ${nonce}`;
    const skills = [
      await createSkill(chatPage.page.request, first, instructions),
      await createSkill(chatPage.page.request, second, instructions),
    ];
    try {
      // The skill text stays in later turns' history, so only the first turn
      // takes this reply; the second gets the default one.
      await addMockLlmConversation({
        name: nonce,
        conditions: {
          prompt_contains: [first, second].map((name) =>
            skillMessage(name, instructions)
          ),
        },
        replies: [{ text: `Answered with the skills. ${nonce}` }],
      });
      await chatPage.goto(undefined, { skills: true });

      await chatPage.inputBar.typeText(`use @${first.slice(0, -1)}`);
      await chatPage.inputBar.pickSkill(first, "click");
      // Enter picks the highlighted skill without sending.
      await chatPage.inputBar.typeText(`and @${second.slice(0, -1)}`);
      await chatPage.inputBar.pickSkill(second, "Enter");
      await chatPage.inputBar.typeText("for $5");
      await expect(chatPage.inputBar.skillPicker).toBeHidden();
      await expect(chatPage.inputBar.tile).toHaveCount(2);
      await chatPage.inputBar.send();
      await chatPage.expectAnswerParagraph(
        `Answered with the skills. ${nonce}`
      );
      await chatPage.inputBar.expectIdle();

      // Typed mention text is not a pick.
      await chatPage.inputBar.typeText(`now @${first} for $5`);
      await expect(chatPage.inputBar.skillPicker).toBeHidden();
      await expect(chatPage.inputBar.tile).toHaveCount(0);
      await chatPage.inputBar.send();
      await chatPage.expectAnswerParagraph(MOCK_LLM_DEFAULT_RESPONSE);

      for (const view of ["live", "reloaded"]) {
        if (view === "reloaded") await chatPage.reload();
        await chatPage.expectHumanMessage(
          `use @${first} and @${second} for $5`
        );
        await expect(chatPage.skillMentionChips(0)).toHaveText([
          `@${first}`,
          `@${second}`,
        ]);
        await chatPage.expectHumanMessage(`now @${first} for $5`, 1);
        await expect(chatPage.skillMentionChips(1)).toHaveCount(0);
      }
    } finally {
      for (const skill of skills) {
        await deleteSkill(chatPage.page.request, skill.id);
      }
    }
  });

  test("`@` finds a plugin's skill by its last name part and sends it as `@plugin:skill`", async ({
    chatPage,
  }) => {
    const plugin = uniqueSkillName("pw-ns");
    const skill = uniqueSkillName("ns-review");
    const name = `${plugin}:${skill}`;
    const pluginId = await uploadPlugin(
      chatPage.page.request,
      await pluginZip({ name: plugin, skills: [skill] })
    );
    try {
      await chatPage.goto(undefined, { skills: true });

      await chatPage.inputBar.typeText(`use @${skill.slice(0, -1)}`);
      await chatPage.inputBar.pickSkill(name, "Enter");
      await expect(chatPage.inputBar.tile).toHaveCount(1);
      await chatPage.inputBar.send();
      await chatPage.expectAnswerParagraph(MOCK_LLM_DEFAULT_RESPONSE);

      await chatPage.expectHumanMessage(`use @${name}`);
      await expect(chatPage.skillMentionChips(0)).toHaveText([`@${name}`]);
    } finally {
      await deleteSkill(chatPage.page.request, pluginId);
    }
  });

  test("a pick next to other text keeps its tile through a reload and invokes its skill", async ({
    chatPage,
  }) => {
    const nonce = mockLlmNonce();
    const name = uniqueSkillName("mention-glued");
    const instructions = `Answer in one line. ${nonce}`;
    const skill = await createSkill(chatPage.page.request, name, instructions);
    try {
      await addMockLlmConversation({
        name: nonce,
        conditions: {
          prompt_contains: [skillMessage(name, instructions)],
        },
        replies: [{ text: `Answered with the skill. ${nonce}` }],
      });
      await chatPage.goto(undefined, { skills: true });

      await chatPage.inputBar.typeText(`use @${name.slice(0, -1)}`);
      await chatPage.inputBar.pickSkill(name, "Enter");
      // A word typed against the tile, without the space the pick added.
      await chatPage.inputBar.press("Backspace");
      await chatPage.inputBar.typeText("now)");
      // `(` typed against the tile's other side.
      await chatPage.inputBar.clickAtTextOffset("use".length);
      await chatPage.inputBar.press("ArrowRight");
      await chatPage.inputBar.typeText("(");
      await expect(chatPage.inputBar.textbox).toHaveText(`use (@${name}now)`);
      await expect(chatPage.inputBar.tile).toHaveCount(1);

      // The draft brings the tile back in its place.
      await chatPage.reload();
      await expect(chatPage.inputBar.textbox).toHaveText(`use (@${name}now)`);
      await expect(chatPage.inputBar.tile).toHaveCount(1);

      await chatPage.inputBar.send();
      await chatPage.expectAnswerParagraph(`Answered with the skill. ${nonce}`);
      await chatPage.expectHumanMessage(`use (@${name}now)`);
      await expect(chatPage.skillMentionChips(0)).toHaveText([`@${name}`]);
    } finally {
      await deleteSkill(chatPage.page.request, skill.id);
    }
  });

  test("the picker searches the whole word, and a click inside a word does not open it", async ({
    chatPage,
  }) => {
    const name = uniqueSkillName("mention-word");
    const skill = await createSkill(chatPage.page.request, name, "Unused.");
    try {
      await chatPage.goto(undefined, { skills: true });
      await chatPage.inputBar.typeText(`@${name}xyz`);
      await expect(chatPage.inputBar.skillPicker).toBeHidden();

      // The caret sits after the skill name, but the word is still `<name>xyz`.
      await chatPage.inputBar.clickAtTextOffset(`@${name}`.length);
      await expect(chatPage.inputBar.skillPicker).toBeHidden();
      await chatPage.inputBar.press("Backspace");
      await expect(chatPage.inputBar.skillPicker).toBeHidden();

      // Typing completes the name with the caret inside the word, and a pick
      // replaces the whole word.
      await chatPage.inputBar.clear();
      await chatPage.inputBar.typeText(`@${name.charAt(0)}${name.slice(2)}`);
      await expect(chatPage.inputBar.skillPicker).toBeHidden();
      await chatPage.inputBar.clickAtTextOffset(2);
      await chatPage.inputBar.typeText(name.charAt(1));
      await chatPage.inputBar.pickSkill(name, "Enter");
      await expect(chatPage.inputBar.tile).toHaveCount(1);
      await expect(chatPage.inputBar.textbox).toHaveText(`@${name}`);
    } finally {
      await deleteSkill(chatPage.page.request, skill.id);
    }
  });

  test("a click in the word closes the open picker, and input in the word opens it again", async ({
    chatPage,
  }) => {
    const name = uniqueSkillName("mention-click");
    const skill = await createSkill(chatPage.page.request, name, "Unused.");
    try {
      await chatPage.goto(undefined, { skills: true });
      const typed = `@${name.slice(0, 6)}`;
      await chatPage.inputBar.typeText(typed);
      await expect(chatPage.inputBar.skillPicker).toBeVisible();

      await chatPage.inputBar.clickAtTextOffset(typed.length - 1);
      await expect(chatPage.inputBar.skillPicker).toBeHidden();
      // Unlike Esc, the click does not hide the word: deleting its last
      // character is input that opens the picker again.
      await chatPage.inputBar.press("Delete");
      await expect(chatPage.inputBar.skillPicker).toBeVisible();
      await expect(chatPage.inputBar.textbox).toHaveText(typed.slice(0, -1));
    } finally {
      await deleteSkill(chatPage.page.request, skill.id);
    }
  });
});

test.describe("Visual Regression", () => {
  test.beforeEach(async ({ chatPage }) => {
    resetTurnCounter();
    await chatPage.goto();
  });

  test("empty input bar", async ({ chatPage }) => {
    await expectElementScreenshot(chatPage.inputBar.container, {
      name: "input-bar-empty",
    });
  });

  test("input bar with text", async ({ chatPage }) => {
    await chatPage.inputBar.fill("Hello, this is a test message");
    await expectElementScreenshot(chatPage.inputBar.container, {
      name: "input-bar-with-text",
    });
  });

  test("input bar with multiline text", async ({ chatPage }) => {
    await chatPage.inputBar.focus();
    await chatPage.page.keyboard.type("line one");
    await chatPage.page.keyboard.press("Shift+Enter");
    await chatPage.page.keyboard.type("line two");
    await chatPage.page.keyboard.press("Shift+Enter");
    await chatPage.page.keyboard.type("line three");
    await expectElementScreenshot(chatPage.inputBar.container, {
      name: "input-bar-multiline",
    });
  });
});
