import { act, render, screen } from "@tests/setup/test-utils";
import { ToastProvider } from "@opal/layouts/toast/components";
import { toast } from "@opal/layouts/toast/store";
import { SvgArrowUpRight, SvgRevert } from "@opal/icons";

afterEach(() => {
  act(() => toast.clearAll());
});

it("keeps a polite live region mounted and announces new toasts in it", () => {
  render(<ToastProvider>{null}</ToastProvider>);

  // A screen reader announces only changes to a live region that already
  // exists, so the region must be there before the first toast.
  const liveRegion = screen
    .getByTestId("toast-container")
    .querySelector('[aria-live="polite"]');
  expect(liveRegion).not.toBeNull();
  expect(liveRegion).toBeEmptyDOMElement();

  act(() => {
    toast.success("Settings saved", { duration: Infinity });
  });

  expect(liveRegion).toHaveTextContent("Settings saved");
});

it("shows each action of a toast that has several", () => {
  const open = jest.fn();
  const undo = jest.fn();
  render(<ToastProvider>{null}</ToastProvider>);

  act(() => {
    toast.success("Moved", {
      duration: Infinity,
      action: { icon: SvgArrowUpRight, label: "Open folder", onClick: open },
      actions: [
        { icon: SvgRevert, label: "Undo", showLabel: true, onClick: undo },
      ],
    });
  });

  act(() => screen.getByRole("button", { name: "Open folder" }).click());
  act(() => screen.getByRole("button", { name: "Undo" }).click());
  expect(open).toHaveBeenCalledTimes(1);
  expect(undo).toHaveBeenCalledTimes(1);
});

it("closes every toast when the persistence preference changes during close all", () => {
  jest.useFakeTimers();
  try {
    render(<ToastProvider>{null}</ToastProvider>);
    act(() => {
      toast.info("First");
      toast.info("Second");
      toast.info("Third");
    });

    act(() => {
      toast.closeAll();
      toast.setPersistentByDefault(true);
    });
    act(() => {
      jest.advanceTimersByTime(1000);
    });

    expect(screen.queryByText("First")).toBeNull();
    expect(screen.queryByText("Second")).toBeNull();
    expect(screen.queryByText("Third")).toBeNull();
  } finally {
    act(() => toast.setPersistentByDefault(false));
    jest.useRealTimers();
  }
});
