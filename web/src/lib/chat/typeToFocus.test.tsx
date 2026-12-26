import { fireEvent, render, screen } from "@tests/setup/test-utils";
import {
  shouldStopOnEscape,
  TYPE_TO_FOCUS_PAGE_PROPS,
  type TypeToFocusTarget,
  typeToFocusHandlers,
  useTypeToFocusOutsidePage,
} from "@/lib/chat/typeToFocus";

function renderPage() {
  const composer: TypeToFocusTarget = {
    focus: jest.fn(),
    paste: jest.fn(),
    recall: jest.fn(),
  };
  const ref = { current: composer };
  render(
    <>
      <div data-testid="page" tabIndex={-1} {...typeToFocusHandlers(ref)}>
        <button type="button">Copy</button>
        <input aria-label="field" />
      </div>
      <div data-testid="outside" tabIndex={-1} />
    </>
  );
  return { composer, page: screen.getByTestId("page") };
}

describe("typeToFocusHandlers", () => {
  it("sends a printable key typed on the page to the composer", () => {
    const { composer, page } = renderPage();
    fireEvent.keyDown(page, { key: "a" });
    expect(composer.focus).toHaveBeenCalledTimes(1);
  });

  it("steps the composer's history with Up and Down on the page", () => {
    const { composer, page } = renderPage();
    fireEvent.keyDown(page, { key: "ArrowUp" });
    fireEvent.keyDown(page, { key: "ArrowDown" });
    expect(composer.recall).toHaveBeenNthCalledWith(1, "previous");
    expect(composer.recall).toHaveBeenNthCalledWith(2, "next");
  });

  it("leaves Up and Down on a focused control to the control", () => {
    const { composer } = renderPage();
    fireEvent.keyDown(screen.getByRole("button", { name: "Copy" }), {
      key: "ArrowUp",
    });
    fireEvent.keyDown(screen.getByTestId("page"), {
      key: "ArrowUp",
      shiftKey: true,
    });
    expect(composer.recall).not.toHaveBeenCalled();
  });

  it("leaves shortcuts and named keys alone", () => {
    const { composer, page } = renderPage();
    fireEvent.keyDown(page, { key: "k", metaKey: true });
    fireEvent.keyDown(page, { key: "1", altKey: true });
    fireEvent.keyDown(page, { key: "Enter" });
    fireEvent.keyDown(page, { key: "Escape" });
    expect(composer.focus).not.toHaveBeenCalled();
  });

  it("leaves keys typed in a field alone", () => {
    const { composer } = renderPage();
    fireEvent.keyDown(screen.getByLabelText("field"), { key: "a" });
    expect(composer.focus).not.toHaveBeenCalled();
  });

  it("leaves Space on a button alone", () => {
    const { composer } = renderPage();
    const button = screen.getByRole("button", { name: "Copy" });
    fireEvent.keyDown(button, { key: " " });
    expect(composer.focus).not.toHaveBeenCalled();
    fireEvent.keyDown(button, { key: "a" });
    expect(composer.focus).toHaveBeenCalledTimes(1);
  });

  it("leaves keys alone while a dialog or menu is open", () => {
    const { composer, page } = renderPage();
    const menu = document.createElement("div");
    menu.setAttribute("role", "menu");
    document.body.append(menu);
    fireEvent.keyDown(page, { key: "a" });
    expect(composer.focus).not.toHaveBeenCalled();
    menu.remove();
  });

  it("ignores keys typed outside the page", () => {
    const { composer } = renderPage();
    fireEvent.keyDown(screen.getByTestId("outside"), { key: "a" });
    fireEvent.keyDown(document.body, { key: "a" });
    expect(composer.focus).not.toHaveBeenCalled();
  });

  it("sends a paste on the page to the composer, but not one in a field", () => {
    const { composer, page } = renderPage();
    const clipboardData = { getData: () => "hello" };

    fireEvent.paste(screen.getByLabelText("field"), { clipboardData });
    expect(composer.paste).not.toHaveBeenCalled();

    const notCancelled = fireEvent.paste(page, { clipboardData });
    expect(notCancelled).toBe(false);
    expect(composer.paste).toHaveBeenCalledWith(clipboardData);
  });
});

describe("useTypeToFocusOutsidePage", () => {
  interface WholeAppProps {
    composer: TypeToFocusTarget | null;
    enabled?: boolean;
  }
  function WholeApp({ composer, enabled = true }: WholeAppProps) {
    const ref = { current: composer };
    useTypeToFocusOutsidePage(ref, enabled);
    return (
      <>
        <button type="button">New Session</button>
        <input aria-label="rename" />
        <div
          data-testid="page"
          tabIndex={-1}
          {...typeToFocusHandlers(ref)}
          {...TYPE_TO_FOCUS_PAGE_PROPS}
        />
      </>
    );
  }
  function newComposer(): TypeToFocusTarget {
    return { focus: jest.fn(), paste: jest.fn(), recall: jest.fn() };
  }

  it("sends a key typed on a sidebar tab or on nothing to the composer", () => {
    const composer = newComposer();
    render(<WholeApp composer={composer} />);
    fireEvent.keyDown(screen.getByRole("button", { name: "New Session" }), {
      key: "a",
    });
    fireEvent.keyDown(document.body, { key: "b" });
    expect(composer.focus).toHaveBeenCalledTimes(2);
  });

  it("takes a key inside the page one time only", () => {
    const composer = newComposer();
    render(<WholeApp composer={composer} />);
    fireEvent.keyDown(screen.getByTestId("page"), { key: "a" });
    expect(composer.focus).toHaveBeenCalledTimes(1);
  });

  it("keeps the rules: a field, Space on a button, a shortcut, Tab", () => {
    const composer = newComposer();
    render(<WholeApp composer={composer} />);
    const tab = screen.getByRole("button", { name: "New Session" });
    fireEvent.keyDown(screen.getByLabelText("rename"), { key: "a" });
    fireEvent.keyDown(tab, { key: " " });
    fireEvent.keyDown(tab, { key: "k", metaKey: true });
    fireEvent.keyDown(tab, { key: "Tab" });
    fireEvent.keyDown(tab, { key: "Enter" });
    expect(composer.focus).not.toHaveBeenCalled();
  });

  it("does nothing while the page is not shown", () => {
    const composer = newComposer();
    render(<WholeApp composer={composer} enabled={false} />);
    fireEvent.keyDown(document.body, { key: "a" });
    expect(composer.focus).not.toHaveBeenCalled();
  });

  it("sends a paste outside the page to the composer", () => {
    const composer = newComposer();
    render(<WholeApp composer={composer} />);
    const clipboardData = { getData: () => "hello" };
    fireEvent.paste(screen.getByRole("button", { name: "New Session" }), {
      clipboardData,
    });
    expect(composer.paste).toHaveBeenCalledWith(clipboardData);
    fireEvent.paste(screen.getByLabelText("rename"), { clipboardData });
    expect(composer.paste).toHaveBeenCalledTimes(1);
  });
});

describe("shouldStopOnEscape", () => {
  function escape(target: EventTarget, init: KeyboardEventInit = {}) {
    const event = new KeyboardEvent("keydown", {
      key: "Escape",
      bubbles: true,
      cancelable: true,
      ...init,
    });
    Object.defineProperty(event, "target", { value: target });
    return event;
  }

  it("stops on Escape on the page or in the composer", () => {
    const composer = document.createElement("div");
    composer.contentEditable = "true";
    document.body.appendChild(composer);
    expect(shouldStopOnEscape(escape(document.body), composer)).toBe(true);
    expect(shouldStopOnEscape(escape(composer), composer)).toBe(true);
    composer.remove();
  });

  it("leaves Escape to another field, an open layer or a handler that took it", () => {
    const field = document.createElement("input");
    document.body.appendChild(field);
    expect(shouldStopOnEscape(escape(field), null)).toBe(false);

    const handled = escape(document.body);
    handled.preventDefault();
    expect(shouldStopOnEscape(handled, null)).toBe(false);

    const dialog = document.createElement("div");
    dialog.setAttribute("role", "dialog");
    document.body.appendChild(dialog);
    expect(shouldStopOnEscape(escape(document.body), null)).toBe(false);
    dialog.remove();
    field.remove();
  });
});
