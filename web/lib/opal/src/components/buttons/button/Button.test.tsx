import { act, render, screen } from "@tests/setup/test-utils";
import userEvent from "@testing-library/user-event";
import { Button } from "@opal/components";
import { SvgDownload } from "@opal/icons";

describe("Button download link", () => {
  it("renders one link that downloads the file under its name", () => {
    render(
      <Button
        href="/api/chat/file/file-1"
        download="report.csv"
        icon={SvgDownload}
      >
        Download
      </Button>
    );

    const link = screen.getByRole("link", { name: "Download" });
    expect(link.tagName).toBe("A");
    expect(link).toHaveAttribute("href", "/api/chat/file/file-1");
    expect(link).toHaveAttribute("download", "report.csv");
    expect(link).toHaveClass("interactive", "interactive-container");
    expect(screen.queryByRole("button")).toBeNull();
    expect(screen.getAllByRole("link")).toHaveLength(1);
  });

  it("keeps the server's file name with download={true}", () => {
    render(
      <Button href="/api/chat/file/file-1" download icon={SvgDownload}>
        Download
      </Button>
    );

    expect(screen.getByRole("link", { name: "Download" })).toHaveAttribute(
      "download",
      ""
    );
  });

  it("takes one tab stop", async () => {
    const user = userEvent.setup();
    render(
      <Button
        href="/api/chat/file/file-1"
        download="report.csv"
        icon={SvgDownload}
        aria-label="Download"
      />
    );

    await user.tab();
    expect(screen.getByRole("link", { name: "Download" })).toHaveFocus();
    await user.tab();
    expect(document.body).toHaveFocus();
  });

  it("disabled, has no URL, takes no focus and does not download", async () => {
    const user = userEvent.setup();
    render(
      <Button href="/api/chat/file/file-1" download="report.csv" disabled>
        Download
      </Button>
    );

    expect(screen.queryByRole("link")).toBeNull();
    const control = screen.getByRole("button", { name: "Download" });
    expect(control).toHaveAttribute("aria-disabled", "true");
    expect(control).not.toHaveAttribute("href");
    expect(control).not.toHaveAttribute("download");
    await user.tab();
    expect(control).not.toHaveFocus();
  });
});

describe("Button label change", () => {
  let rect: jest.SpyInstance;
  let motion: jest.SpyInstance;
  beforeEach(() => {
    jest.useFakeTimers();
    // jsdom has no layout and the test setup reduces motion. A width that
    // follows the text and full motion run every step of the change.
    rect = jest
      .spyOn(HTMLElement.prototype, "getBoundingClientRect")
      .mockImplementation(function (this: HTMLElement) {
        return { width: (this.textContent ?? "").length * 8 } as DOMRect;
      });
    motion = jest
      .spyOn(window, "matchMedia")
      .mockReturnValue({ matches: false } as MediaQueryList);
  });
  // Each step starts its fallback timer only after React renders the last one.
  const finishChange = () => {
    for (let step = 0; step < 3; step++) {
      act(() => jest.advanceTimersByTime(300));
    }
  };
  afterEach(() => {
    rect.mockRestore();
    motion.mockRestore();
    jest.useRealTimers();
  });

  it("is aria-disabled and ignores clicks until the new label shows", () => {
    const onClick = jest.fn();
    const view = render(<Button onClick={onClick}>Continue</Button>);
    view.rerender(<Button onClick={onClick}>Add marketplace</Button>);

    const button = screen.getByRole("button");
    expect(button).toHaveAttribute("aria-disabled", "true");
    button.click();
    expect(onClick).not.toHaveBeenCalled();

    // The old text has faded out and the width moves to the new text.
    act(() => jest.advanceTimersByTime(300));
    expect(button).toHaveTextContent("Add marketplace");
    expect(button).toHaveAttribute("aria-disabled", "true");
    button.click();
    expect(onClick).not.toHaveBeenCalled();

    finishChange();
    expect(button).not.toHaveAttribute("aria-disabled");
    button.click();
    expect(onClick).toHaveBeenCalledTimes(1);
  });

  it("keeps a disabled button aria-disabled after the change", () => {
    const view = render(<Button disabled>Continue</Button>);
    view.rerender(<Button disabled>Add marketplace</Button>);
    finishChange();
    expect(screen.getByRole("button")).toHaveAttribute("aria-disabled", "true");
  });

  it("ends with the disabled state set during the change", () => {
    const view = render(<Button>Accept</Button>);
    view.rerender(<Button disabled>Accepting</Button>);
    act(() => jest.advanceTimersByTime(100));
    view.rerender(<Button>Accepting</Button>);
    finishChange();
    expect(screen.getByRole("button")).not.toHaveAttribute("aria-disabled");

    view.rerender(<Button>Accept</Button>);
    act(() => jest.advanceTimersByTime(100));
    view.rerender(<Button disabled>Accept</Button>);
    finishChange();
    expect(screen.getByRole("button")).toHaveAttribute("aria-disabled", "true");
  });

  it("takes a disabled change in the render that ends the change", () => {
    const view = render(<Button disabled>Accept</Button>);
    view.rerender(<Button disabled>Accepting</Button>);
    act(() => jest.advanceTimersByTime(300));
    expect(screen.getByRole("button")).toHaveAttribute("aria-disabled", "true");
    act(() => {
      jest.advanceTimersByTime(300);
      view.rerender(<Button>Accepting</Button>);
    });
    expect(screen.getByRole("button")).not.toHaveAttribute("aria-disabled");

    view.rerender(<Button>Accept</Button>);
    act(() => jest.advanceTimersByTime(300));
    act(() => {
      jest.advanceTimersByTime(300);
      view.rerender(<Button disabled>Accept</Button>);
    });
    expect(screen.getByRole("button")).toHaveAttribute("aria-disabled", "true");
  });
});
