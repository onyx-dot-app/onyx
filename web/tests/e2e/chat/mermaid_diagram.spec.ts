import { test, expect } from "@tests/e2e/chat/fixtures";
import { MermaidDiagram } from "@tests/e2e/pages/MermaidDiagram";
import { addMockLlmConversation, mockLlmNonce } from "@tests/e2e/utils/mockLlm";

const DIAGRAM = [
  "flowchart LR",
  "  accTitle: Release pipeline",
  "  Build --> Test --> Deploy",
].join("\n");
const BROKEN = "flowchart LR\n  Build --> -->";

test("an answer's mermaid fence renders as a diagram with a large view", async ({
  chatPage,
}) => {
  const nonce = mockLlmNonce();
  await addMockLlmConversation({
    name: nonce,
    conditions: { prompt_contains: [nonce] },
    replies: [
      { text: "The pipeline:\n\n```mermaid\n" + DIAGRAM + "\n```\n\nDone." },
    ],
  });

  await chatPage.goto();
  await chatPage.inputBar.fill(`Draw the release pipeline. ${nonce}`);
  await chatPage.inputBar.send();

  const diagram = new MermaidDiagram(chatPage.aiMessage());
  await diagram.expectDiagram("Release pipeline", "Deploy");
  await diagram.expectNoScratchNodes();

  await diagram.showCode();
  await chatPage.expectAnswerCode("Build --> Test --> Deploy");
  await diagram.showDiagram();
  await diagram.expectDiagram("Release pipeline", "Deploy");

  await diagram.expand();
  await diagram.zoomIn();
  await expect(diagram.downloadLink).toHaveAttribute(
    "href",
    /^data:image\/svg\+xml/
  );
  await diagram.closeViewer();
});

test("a mermaid fence that does not parse shows its code with a notice", async ({
  chatPage,
}) => {
  const nonce = mockLlmNonce();
  await addMockLlmConversation({
    name: nonce,
    conditions: { prompt_contains: [nonce] },
    replies: [{ text: "```mermaid\n" + BROKEN + "\n```" }],
  });

  await chatPage.goto();
  await chatPage.inputBar.fill(`Draw a broken diagram. ${nonce}`);
  await chatPage.inputBar.send();

  const diagram = new MermaidDiagram(chatPage.aiMessage());
  await diagram.expectRenderError("Build --> -->");
  await diagram.expectNoScratchNodes();
});
