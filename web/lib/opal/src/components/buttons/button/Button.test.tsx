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
    // jsdom has no layout and the test setup reduces motion; a label with a
    // width and full motion animates its change.
    rect = jest
      .spyOn(HTMLElement.prototype, "getBoundingClientRect")
      .mockReturnValue({ width: 80 } as DOMRect);
    motion = jest
      .spyOn(window, "matchMedia")
      .mockReturnValue({ matches: false } as MediaQueryList);
  });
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

    act(() => jest.advanceTimersByTime(1000));
    expect(button).not.toHaveAttribute("aria-disabled");
    expect(button).toHaveTextContent("Add marketplace");
    button.click();
    expect(onClick).toHaveBeenCalledTimes(1);
  });

  it("keeps a disabled button aria-disabled after the change", () => {
    const view = render(<Button disabled>Continue</Button>);
    view.rerender(<Button disabled>Add marketplace</Button>);
    act(() => jest.advanceTimersByTime(1000));
    expect(screen.getByRole("button")).toHaveAttribute("aria-disabled", "true");
  });
});
