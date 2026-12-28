import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import userEvent from "@testing-library/user-event";
import { MarkdownTable } from "@/lib/answerText/scrollableMarkdown";

test("an overflowing table expands from the keyboard and retains its copy action", async () => {
  const { container } = render(
    <MarkdownTable
      node={{ type: "element", tagName: "table", properties: {}, children: [] }}
    >
      <tbody>
        <tr>
          <td>Budget</td>
        </tr>
      </tbody>
    </MarkdownTable>
  );
  const scroller = container.querySelector(".markdown-table-breakout");
  if (!(scroller instanceof HTMLElement))
    throw new Error("Missing table scroller");
  expect(screen.queryByRole("button", { name: "Expand table" })).toBeNull();
  // A nearly full-width phone table has no more room in a dialog.
  Object.defineProperties(scroller, {
    scrollWidth: { value: 1600, configurable: true },
    clientWidth: { value: window.innerWidth - 28, configurable: true },
  });
  fireEvent.resize(window);
  expect(screen.queryByRole("button", { name: "Expand table" })).toBeNull();
  expect(
    screen.getByRole("button", { name: "Copy table" })
  ).toBeInTheDocument();

  Object.defineProperties(scroller, {
    scrollWidth: { value: 1000 },
    clientWidth: { value: 400 },
  });
  fireEvent.resize(window);
  const measureStyle = jest.spyOn(window, "getComputedStyle");
  try {
    fireEvent.scroll(scroller);
    expect(measureStyle).not.toHaveBeenCalledWith(document.documentElement);
  } finally {
    measureStyle.mockRestore();
  }
  fireEvent.keyDown(scroller, { key: "ArrowRight" });
  expect(scroller.scrollLeft).toBeGreaterThan(0);
  fireEvent.keyDown(scroller, { key: "ArrowLeft" });
  expect(scroller.scrollLeft).toBe(0);
  const trigger = screen.getByRole("button", { name: "Expand table" });
  await userEvent.tab();
  expect(trigger).toHaveFocus();
  await userEvent.keyboard("{Enter}");

  const dialog = await screen.findByRole("dialog", { name: "Expanded Table" });
  expect(
    within(dialog).getByRole("cell", { name: "Budget" })
  ).toBeInTheDocument();
  expect(
    within(dialog).getByRole("button", { name: "Copy table" })
  ).toBeInTheDocument();
  await userEvent.keyboard("{Escape}");
  await waitFor(() => expect(trigger).toHaveFocus());
});

test("a table taller than its scroller is a keyboard stop", () => {
  const { container } = render(
    <MarkdownTable>
      <tbody>
        <tr>
          <td>Budget</td>
        </tr>
      </tbody>
    </MarkdownTable>
  );
  const scroller = container.querySelector(".markdown-table-breakout");
  if (!(scroller instanceof HTMLElement))
    throw new Error("Missing table scroller");
  expect(scroller).not.toHaveAttribute("tabindex");
  Object.defineProperties(scroller, {
    scrollHeight: { value: 900 },
    clientHeight: { value: 384 },
  });
  fireEvent.resize(window);
  expect(scroller).toHaveAttribute("tabindex", "0");
});
