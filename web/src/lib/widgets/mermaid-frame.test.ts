/**
 * @jest-environment jsdom
 */
import { renderMermaid } from "@/lib/answerText/mermaid";
import { drawDiagram } from "@/lib/widgets/mermaid-frame";

jest.mock("@/lib/answerText/mermaid", () => ({ renderMermaid: jest.fn() }));

test("an invalid diagram signals the host without relying on unhandledrejection across origins", async () => {
  const failed = jest.fn();
  Object.assign(window, {
    onyx: { theme: { mode: "light", variables: {} }, onThemeChange: jest.fn() },
  });
  jest
    .mocked(renderMermaid)
    .mockResolvedValue({ ok: false, message: "Invalid diagram" });
  await drawDiagram("invalid", failed);
  expect(failed).toHaveBeenCalledTimes(1);
});
