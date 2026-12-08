import { act, fireEvent, render, screen } from "@tests/setup/test-utils";
import { ToastProvider } from "@opal/layouts/toast/components";
import { toast, useErrorToast } from "@opal/layouts/toast/store";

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

function ErrorToastHarness({ onRetry }: { onRetry: () => void }) {
  useErrorToast(new Error("down"), {
    id: "load-error",
    message: "Could not load",
    retry: { label: "Retry", onRetry },
  });
  return null;
}

it("the retry button calls the caller's latest callback", () => {
  const first = jest.fn();
  const latest = jest.fn();
  const { rerender } = render(
    <ToastProvider>
      <ErrorToastHarness onRetry={first} />
    </ToastProvider>
  );
  rerender(
    <ToastProvider>
      <ErrorToastHarness onRetry={latest} />
    </ToastProvider>
  );

  fireEvent.click(screen.getByRole("button", { name: "Retry" }));

  expect(latest).toHaveBeenCalledTimes(1);
  expect(first).not.toHaveBeenCalled();
});
