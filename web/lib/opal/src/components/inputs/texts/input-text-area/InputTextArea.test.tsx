import { act, render, screen } from "@testing-library/react";
import { InputTextArea } from "@opal/components/inputs/texts/input-text-area/components";

test("an auto-resizing field sets its height again when its width changes", () => {
  let notify = () => {};
  const OriginalObserver = global.ResizeObserver;
  global.ResizeObserver = class {
    constructor(callback: () => void) {
      notify = callback;
    }
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver;
  let width = 400;
  let contentHeight = 100;
  const widthSpy = jest
    .spyOn(HTMLElement.prototype, "clientWidth", "get")
    .mockImplementation(() => width);
  const heightSpy = jest
    .spyOn(HTMLElement.prototype, "scrollHeight", "get")
    .mockImplementation(() => contentHeight);
  try {
    render(
      <InputTextArea
        aria-label="Text"
        autoResize
        rows={1}
        value="long text"
        onChange={jest.fn()}
      />
    );
    const field = screen.getByRole("textbox", { name: "Text" });
    expect(field.style.height).toBe("100px");
    width = 200;
    contentHeight = 200;
    act(() => notify());
    expect(field.style.height).toBe("200px");
  } finally {
    widthSpy.mockRestore();
    heightSpy.mockRestore();
    global.ResizeObserver = OriginalObserver;
  }
});

test("the text keeps clear of a right section over the field's corner", () => {
  const widthSpy = jest
    .spyOn(HTMLElement.prototype, "offsetWidth", "get")
    .mockImplementation(() => 24);
  try {
    const { rerender } = render(
      <InputTextArea
        aria-label="Text"
        value=""
        onChange={jest.fn()}
        rightSection={<button type="button">Insert</button>}
      />
    );
    const field = screen.getByRole("textbox", { name: "Text" });
    // The section sits at the page's end side, so the space goes there, not
    // on the text's own end (dir="auto" text can run the other way).
    expect(field.style.paddingRight).toBe("calc(24px + 0.25rem)");
    expect(field.style.paddingInlineEnd).toBe("");

    rerender(<InputTextArea aria-label="Text" value="" onChange={jest.fn()} />);
    expect(field.style.paddingRight).toBe("");
  } finally {
    widthSpy.mockRestore();
  }
});

test("on a right-to-left page the space goes on the left, beside the section", () => {
  const widthSpy = jest
    .spyOn(HTMLElement.prototype, "offsetWidth", "get")
    .mockImplementation(() => 24);
  try {
    render(
      <div dir="rtl">
        <InputTextArea
          aria-label="Text"
          value=""
          onChange={jest.fn()}
          rightSection={<button type="button">Insert</button>}
        />
      </div>
    );
    const field = screen.getByRole("textbox", { name: "Text" });
    expect(field.style.paddingLeft).toBe("calc(24px + 0.25rem)");
    expect(field.style.paddingRight).toBe("");
  } finally {
    widthSpy.mockRestore();
  }
});

test("the loader sits in the right section, so the section does not cover it", () => {
  render(
    <InputTextArea
      aria-label="Text"
      loading
      rightSection={<button type="button">Expand</button>}
      value=""
      onChange={jest.fn()}
    />
  );
  const right = screen.getByRole("button", { name: "Expand" }).parentElement!;
  expect(right).toContainElement(screen.getByRole("status"));
});
