/**
 * @jest-environment jsdom
 */
import { act, screen } from "@testing-library/react";
import type { WidgetTheme } from "@onyx-ai/shared/widgets";
import { drawDiagram } from "@/lib/widgets/dil-frame";

test("draws a card in the frame's body and follows the chat's theme", async () => {
  const callbacks: Array<(theme: WidgetTheme) => void> = [];
  Object.assign(window, {
    onyx: {
      theme: { mode: "dark", variables: {}, reducedMotion: false },
      onThemeChange: (callback: (theme: WidgetTheme) => void) =>
        callbacks.push(callback),
    },
  });
  const failed = jest.fn();
  await act(async () =>
    drawDiagram(
      '<card title="Seats"><metric label="Total" value={40 * 18} unit="usd"/></card>',
      failed
    )
  );
  expect(screen.getByText("Seats")).toBeTruthy();
  expect(screen.getByText("$720")).toBeTruthy();
  expect(document.documentElement.classList.contains("dark")).toBe(true);
  act(() =>
    callbacks[0]!({ mode: "light", variables: {}, reducedMotion: false })
  );
  expect(document.documentElement.classList.contains("dark")).toBe(false);
  expect(failed).not.toHaveBeenCalled();
});
