import { test, expect, Page, type Request } from "@playwright/test";
import { loginAsRandomUser } from "../utils/auth";
import { FilePreviewPanelPage } from "@tests/e2e/pages/FilePreviewPanelPage";
import * as fs from "fs";
import * as path from "path";

/**
 * Builds a newline-delimited JSON stream body matching the packet
 * format that useChatController expects:
 *
 * 1. MessageResponseIDInfo — identifies the user/assistant messages
 * 2. Packet-wrapped streaming objects ({placement, obj}) — the actual content
 * 3. BackendMessage — the final completed message
 *
 * Each line is a raw JSON object parsed by handleSSEStream.
 */
function buildMockStream(messageContent: string): string {
  const packets = [
    // 1. Message ID info — tells the frontend the message IDs
    JSON.stringify({
      user_message_id: 1,
      reserved_assistant_message_id: 2,
    }),
    // 2. Streaming content packets wrapped in {placement, obj}
    JSON.stringify({
      placement: { turn_index: 0 },
      obj: {
        type: "message_start",
        id: "mock-message-id",
        content: "",
        final_documents: null,
      },
    }),
    JSON.stringify({
      placement: { turn_index: 0 },
      obj: {
        type: "message_delta",
        content: messageContent,
      },
    }),
    JSON.stringify({
      placement: { turn_index: 0 },
      obj: {
        type: "message_end",
      },
    }),
    JSON.stringify({
      placement: { turn_index: 0 },
      obj: {
        type: "stop",
        stop_reason: "finished",
      },
    }),
    // 3. Final BackendMessage — the completed message record
    JSON.stringify({
      message_id: 2,
      message_type: "assistant",
      research_type: null,
      parent_message: 1,
      latest_child_message: null,
      message: messageContent,
      rephrased_query: null,
      context_docs: null,
      time_sent: new Date().toISOString(),
      citations: {},
      files: [],
      tool_call: null,
      overridden_model: null,
    }),
  ];
  return packets.join("\n") + "\n";
}

/**
 * Sends a message while intercepting the backend response with
 * a controlled mock stream. Returns once the AI message renders.
 */
async function sendMessageWithMockResponse(
  page: Page,
  userMessage: string,
  mockResponseContent: string
) {
  const existingMessageCount = await page
    .locator('[data-testid="onyx-ai-message"]')
    .count();

  // Intercept the send-chat-message endpoint and return our mock stream
  await page.route("**/api/chat/send-chat-message", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: buildMockStream(mockResponseContent),
    });
  });

  await page.locator("#onyx-chat-input-textbox").click();
  await page.locator("#onyx-chat-input-textbox").fill(userMessage);
  await page.locator("#onyx-chat-input-send-button").click();

  // Wait for the AI message to appear
  await expect(page.locator('[data-testid="onyx-ai-message"]')).toHaveCount(
    existingMessageCount + 1,
    { timeout: 30000 }
  );

  // Unroute so future requests go through normally
  await page.unroute("**/api/chat/send-chat-message");
}

const MOCK_FILE_ID = "00000000-0000-0000-0000-000000000001";

/** The request for the mock file's stored PDF. */
function isMockFilePdfPreview(url: URL): boolean {
  return (
    url.pathname === `/api/chat/file/${MOCK_FILE_ID}` &&
    url.searchParams.get("preview") === "pdf"
  );
}

test.describe("File previews from chat file links", () => {
  test.beforeEach(async ({ page }) => {
    await page.context().clearCookies();
    await loginAsRandomUser(page);
    await page.goto("/app");
    await page.waitForLoadState("networkidle");
  });

  test("clicking a text file link opens its preview in a panel tab", async ({
    page,
  }) => {
    const mockContent = `Here is your file: [notes.txt](/api/chat/file/${MOCK_FILE_ID})`;

    // Mock the file endpoint to return text content
    await page.route(`**/api/chat/file/${MOCK_FILE_ID}`, async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "text/plain",
        body: "Hello from the mock file!",
      });
    });

    await sendMessageWithMockResponse(page, "Give me the file", mockContent);

    const preview = new FilePreviewPanelPage(page, "notes.txt");
    await preview.openFromLastAnswer();
    await preview.expectDownloadLink();
    await preview.expectText("Hello from the mock file!");
  });

  test("clicking a code file link opens its preview in a panel tab, with its line count", async ({
    page,
  }) => {
    const mockContent = `Here is your script: [app.py](/api/chat/file/${MOCK_FILE_ID})`;
    const pythonCode = 'def hello():\n    print("Hello, world!")';

    // Mock the file endpoint to return Python code
    await page.route(`**/api/chat/file/${MOCK_FILE_ID}`, async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/octet-stream",
        body: pythonCode,
      });
    });

    await sendMessageWithMockResponse(page, "Give me the script", mockContent);

    const preview = new FilePreviewPanelPage(page, "app.py");
    await preview.openFromLastAnswer();
    await preview.expectText("2 lines");
    await preview.expectText("Hello, world!");
    await preview.expectDownloadLinkWithTooltip();
  });

  test("download button triggers file download", async ({ page }) => {
    const mockContent = `Here: [data.csv](/api/chat/file/${MOCK_FILE_ID})`;

    await page.route(`**/api/chat/file/${MOCK_FILE_ID}`, async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "text/csv",
        body: "name,age\nAlice,30\nBob,25",
      });
    });

    await sendMessageWithMockResponse(page, "Give me the csv", mockContent);

    const preview = new FilePreviewPanelPage(page, "data.csv");
    await preview.openFromLastAnswer();
    const download = await preview.download();
    expect(download.suggestedFilename()).toContain("data.csv");
  });

  test("clicking a .docx file link without a stored PDF has the server convert it, then shows the PDF", async ({
    page,
  }) => {
    const mockContent = `Here is your document: [report.docx](/api/chat/file/${MOCK_FILE_ID})`;
    const pdfBuffer = fs.readFileSync(
      path.join(__dirname, "../fixtures/two_pages.pdf")
    );
    await page.route(isMockFilePdfPreview, (route) =>
      route.request().method() === "GET"
        ? route.fulfill({
            status: 409,
            contentType: "application/json",
            body: JSON.stringify({
              error_code: "PREVIEW_NOT_READY",
              detail: "The file has no stored preview",
            }),
          })
        : route.fallback()
    );
    const isConversion = (request: Request) =>
      request.method() === "POST" &&
      new URL(request.url()).pathname ===
        `/api/chat/file/${MOCK_FILE_ID}/preview`;
    await page.route(
      (url) => url.pathname === `/api/chat/file/${MOCK_FILE_ID}/preview`,
      (route) =>
        isConversion(route.request())
          ? route.fulfill({
              status: 200,
              contentType: "application/pdf",
              body: pdfBuffer,
            })
          : route.fallback()
    );
    const conversion = page.waitForRequest(isConversion);

    await sendMessageWithMockResponse(
      page,
      "Give me the document",
      mockContent
    );

    const preview = new FilePreviewPanelPage(page, "report.docx");
    await preview.openFromLastAnswer();
    await conversion;
    await preview.expectDownloadLink();
    await preview.expectPdfPage(1, 2);
  });

  test("a .pptx file that the server cannot convert shows that it has no preview", async ({
    page,
  }) => {
    const mockContent = `Here is your deck: [deck.pptx](/api/chat/file/${MOCK_FILE_ID})`;
    await page.route(isMockFilePdfPreview, (route) =>
      route.fulfill({
        status: 422,
        contentType: "application/json",
        body: JSON.stringify({
          error_code: "PREVIEW_UNAVAILABLE",
          detail: "The file cannot be converted to a PDF",
        }),
      })
    );

    await sendMessageWithMockResponse(page, "Give me the deck", mockContent);

    const preview = new FilePreviewPanelPage(page, "deck.pptx");
    await preview.openFromLastAnswer();
    await preview.expectNoPreview();
  });

  test("clicking a PDF file link opens its preview in a panel tab and pages through it", async ({
    page,
  }) => {
    const mockContent = `Here is your report: [report.pdf](/api/chat/file/${MOCK_FILE_ID})`;
    const pdfBuffer = fs.readFileSync(
      path.join(__dirname, "../fixtures/two_pages.pdf")
    );

    await page.route(`**/api/chat/file/${MOCK_FILE_ID}`, async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/pdf",
        body: pdfBuffer,
      });
    });

    await sendMessageWithMockResponse(page, "Give me the report", mockContent);

    const preview = new FilePreviewPanelPage(page, "report.pdf");
    await preview.openFromLastAnswer();
    await preview.expectPdfPage(1, 2);
    await preview.nextPdfPage();
    await preview.expectPdfPage(2, 2);
    await preview.expectLastPdfPage();
  });

  test("clicking a legacy .doc file link shows unsupported message", async ({
    page,
  }) => {
    const mockContent = `Here is your document: [old_report.doc](/api/chat/file/${MOCK_FILE_ID})`;

    await page.route(`**/api/chat/file/${MOCK_FILE_ID}`, async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/msword",
        body: "fake binary content",
      });
    });

    await sendMessageWithMockResponse(
      page,
      "Give me the old document",
      mockContent
    );

    const preview = new FilePreviewPanelPage(page, "old_report.doc");
    await preview.openFromLastAnswer();
    await preview.expectDownloadLink();
    await preview.expectUnsupported();
  });
});
