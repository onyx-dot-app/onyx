import { test, expect } from "@tests/e2e/chat/fixtures";
import { MermaidDiagram } from "@tests/e2e/pages/MermaidDiagram";
import {
  addMockLlmConversation,
  mockLlmNonce,
  releaseMockLlmGate,
} from "@tests/e2e/utils/mockLlm";

const DIAGRAM = [
  "flowchart LR",
  "  accTitle: Release pipeline",
  "  Build --> Test --> Deploy",
].join("\n");

const mermaidTest = test.extend<{ sessionId: string }>({
  sessionId: async ({ api }, use) => {
    const sessionId = await api.createChatSession("Mermaid diagrams");
    try {
      await use(sessionId);
    } finally {
      await api.deleteChatSession(sessionId);
    }
  },
});

/** Scripts one answer and sends the question that gets it. */
async function ask(
  chatPage: {
    inputBar: { fill(text: string): Promise<void>; send(): Promise<void> };
  },
  replies: Parameters<typeof addMockLlmConversation>[0]["replies"]
): Promise<string> {
  const nonce = mockLlmNonce();
  await addMockLlmConversation({
    name: nonce,
    conditions: { prompt_contains: [nonce] },
    replies,
  });
  await chatPage.inputBar.fill(`Draw it. ${nonce}`);
  await chatPage.inputBar.send();
  return nonce;
}

mermaidTest(
  "an answer's mermaid fence renders as a diagram with a large view",
  async ({ chatPage, sessionId }) => {
    await chatPage.goto(sessionId);
    await ask(chatPage, [
      { text: "The pipeline:\n\n```mermaid\n" + DIAGRAM + "\n```\n\nDone." },
    ]);

    const diagram = new MermaidDiagram(chatPage.aiMessage());
    await diagram.expectDiagram("Release pipeline", "Deploy");
    await diagram.expectNoScratchNodes();

    await diagram.showCode();
    await diagram.expectCode("Build --> Test --> Deploy", "Release pipeline");
    await diagram.showDiagram();
    await diagram.expectDiagram("Release pipeline", "Deploy");

    await diagram.expand();
    await diagram.zoomIn();
    // The pointer leaves a tooltip just before Escape, which still closes
    // the viewer.
    await diagram.showZoomTooltip();
    expect(await diagram.download()).toBe("diagram.svg");
    await diagram.closeViewer();
  }
);

mermaidTest(
  "a mermaid fence that does not parse shows its code with Mermaid's message",
  async ({ chatPage, sessionId }) => {
    await chatPage.goto(sessionId);
    await ask(chatPage, [
      { text: "```mermaid\nflowchart LR\n  A --> -->\n```" },
    ]);

    const diagram = new MermaidDiagram(chatPage.aiMessage());
    await diagram.expectRenderError("Parse error on line 2", "A --> -->");
    await diagram.expectNoScratchNodes();
  }
);

mermaidTest(
  "a diagram's source cannot run script, use HTML or style the page",
  async ({ chatPage, page, sessionId }) => {
    const dialogs: string[] = [];
    page.on("dialog", (dialog) => {
      dialogs.push(dialog.message());
      void dialog.dismiss();
    });
    await chatPage.goto(sessionId);
    await ask(chatPage, [
      {
        text: [
          "```mermaid",
          '%%{init: {"securityLevel":"loose","htmlLabels":true,"themeCSS":"@keyframes onyxinjected{from{opacity:0}}"}}%%',
          "flowchart LR",
          '  A["<img src=x onerror=alert(1)>"] --> B[Next]',
          '  click A href "javascript:alert(2)"',
          "  click B call alert(3)",
          "```",
        ].join("\n"),
      },
    ]);

    const diagram = new MermaidDiagram(chatPage.aiMessage());
    // HTML labels would make it a render error: the diagram shows instead.
    await diagram.expectDiagram("Diagram", "Next");
    await diagram.expectInert("Diagram");
    await diagram.expectScopedCss("Diagram");
    await diagram.expectContained("Diagram");
    await diagram.openByClick();
    await diagram.clickInViewer("Next");
    await diagram.dismissViewer();
    expect(dialogs).toEqual([]);
    expect(await diagram.hasKeyframes("onyxinjected")).toBe(false);
  }
);

mermaidTest(
  "a diagram's class styles cannot reach the page",
  async ({ chatPage, sessionId }) => {
    await chatPage.goto(sessionId);
    await ask(chatPage, [
      {
        text: [
          "```mermaid",
          "stateDiagram-v2",
          "  classDef a content:'}@x{'",
          "  classDef b content:'}body{background:url(https://evil.example/exfil)}x{'",
          "  A --> B",
          "  class A a",
          "  class B b",
          "```",
        ].join("\n"),
      },
    ]);

    const diagram = new MermaidDiagram(chatPage.aiMessage());
    await diagram.expectDiagram("Diagram", "B");
    await diagram.expectScopedCss("Diagram");
    await diagram.expectPageBackgroundWithout(/evil/);
  }
);

mermaidTest(
  "a streaming fence stays code until it closes, then switches in place",
  async ({ chatPage, sessionId }) => {
    const source = [
      "flowchart LR",
      "  Build --> Test",
      "  Test --> Package",
      "  Package --> Stage",
      "  Stage --> Deploy",
      "  Deploy --> Monitor",
    ].join("\n");
    // The first third streams first: it ends inside the fence.
    const text =
      "```mermaid\n" +
      source +
      "\n```\n\n" +
      "The pipeline runs from left to right. ".repeat(6).trim();
    await chatPage.goto(sessionId);
    const gate = mockLlmNonce();
    await ask(chatPage, [{ text, pause_after_first_chunk: gate }]);
    try {
      // A reply has no AI message element until it ends.
      const diagram = new MermaidDiagram(chatPage.messageRows.last());
      await diagram.expectCode("Build --> Test");
      await diagram.markPanel();

      await releaseMockLlmGate(gate);

      await diagram.expectDiagram("Diagram", "Monitor");
      await diagram.expectPanelKept();
    } finally {
      await releaseMockLlmGate(gate);
    }
  }
);
