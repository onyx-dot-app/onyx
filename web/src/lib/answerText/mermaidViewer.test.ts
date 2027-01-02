import { fitView } from "@/lib/answerText/mermaidViewer";

const BOX = { width: 1200, height: 600 };

test("a tall diagram uses the whole height", () => {
  const view = fitView(BOX, { width: 400, height: 1100 }, 0.5);
  expect(1100 * view.scale).toBeCloseTo(BOX.height - 48);
});

test("a small diagram grows only up to twice its size", () => {
  expect(fitView(BOX, { width: 50, height: 20 }, 1).scale).toBe(2);
});
