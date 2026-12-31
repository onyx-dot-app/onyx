import { act, cleanup, renderHook } from "@testing-library/react";
import { listenForHistoryGuards } from "@opal/navigation";
import useUnsavedChangesGuard from "@/hooks/useUnsavedChangesGuard";
import {
  UnsavedChangesNavigationProvider,
  useUnsavedChangesNavigation,
} from "@/providers/UnsavedChangesNavigationProvider";

const mockReplace = jest.fn();

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  useRouter: () => ({ replace: mockReplace }),
}));

describe("useUnsavedChangesGuard", () => {
  // The app's provider installs this before the router's listener; here it
  // goes before each test's stand-in router.
  let stopListening: () => void = () => undefined;
  beforeEach(() => {
    stopListening = listenForHistoryGuards();
  });
  afterEach(() => stopListening());

  /** The browser shows the entry at `url` with `state`, as Back does. */
  function popTo(state: unknown, url: string) {
    act(() => {
      window.history.replaceState(state, "", url);
      window.dispatchEvent(new PopStateEvent("popstate"));
    });
  }

  afterEach(() => {
    cleanup();
    jest.restoreAllMocks();
    mockReplace.mockReset();
    document.body.replaceChildren();
  });

  it("warns before unloading only while dirty", () => {
    const { rerender } = renderHook(
      ({ isDirty }) => useUnsavedChangesGuard({ isDirty }),
      { initialProps: { isDirty: true } }
    );

    const dirtyEvent = new Event("beforeunload", { cancelable: true });
    act(() => window.dispatchEvent(dirtyEvent));
    expect(dirtyEvent.defaultPrevented).toBe(true);

    rerender({ isDirty: false });
    const cleanEvent = new Event("beforeunload", { cancelable: true });
    act(() => window.dispatchEvent(cleanEvent));
    expect(cleanEvent.defaultPrevented).toBe(false);
  });

  it("defers requested navigation until discard is confirmed", () => {
    const navigate = jest.fn();
    const onDiscard = jest.fn();
    const { result } = renderHook(() =>
      useUnsavedChangesGuard({ isDirty: true, onDiscard })
    );

    act(() => result.current.requestLeave(navigate));
    expect(result.current.confirmationOpen).toBe(true);
    expect(navigate).not.toHaveBeenCalled();

    act(() => result.current.discardAndLeave());
    expect(onDiscard).toHaveBeenCalledTimes(1);
    expect(navigate).toHaveBeenCalledTimes(1);
    expect(result.current.confirmationOpen).toBe(false);
  });

  it("guards navigation requested by another component", () => {
    const navigate = jest.fn();
    const { result } = renderHook(
      () => ({
        guard: useUnsavedChangesGuard({ isDirty: true }),
        navigation: useUnsavedChangesNavigation(),
      }),
      { wrapper: UnsavedChangesNavigationProvider }
    );

    act(() => result.current.navigation.requestNavigation(navigate));
    expect(result.current.guard.confirmationOpen).toBe(true);
    expect(navigate).not.toHaveBeenCalled();

    act(() => result.current.guard.discardAndLeave());
    expect(navigate).toHaveBeenCalledTimes(1);
  });

  it("cancels pending navigation without discarding changes", () => {
    const navigate = jest.fn();
    const onDiscard = jest.fn();
    const { result } = renderHook(() =>
      useUnsavedChangesGuard({ isDirty: true, onDiscard })
    );

    act(() => result.current.requestLeave(navigate));
    act(() => result.current.cancelLeave());
    expect(result.current.confirmationOpen).toBe(false);
    expect(onDiscard).not.toHaveBeenCalled();
    expect(navigate).not.toHaveBeenCalled();
  });

  it("guards unmodified internal link clicks", () => {
    const { result } = renderHook(() =>
      useUnsavedChangesGuard({ isDirty: true })
    );
    const link = document.createElement("a");
    link.href = "/target?tab=one#section";
    document.body.append(link);

    const event = new MouseEvent("click", {
      bubbles: true,
      cancelable: true,
      button: 0,
    });
    act(() => link.dispatchEvent(event));

    expect(event.defaultPrevented).toBe(true);
    expect(result.current.confirmationOpen).toBe(true);
    expect(mockReplace).not.toHaveBeenCalled();

    act(() => result.current.discardAndLeave());
    expect(mockReplace).toHaveBeenCalledWith("/target?tab=one#section");
  });

  it("asks before browser Back leaves dirty changes, and goes back on discard", () => {
    const router = jest.fn();
    window.addEventListener("popstate", router);
    const pushState = jest.spyOn(window.history, "pushState");
    const back = jest.spyOn(window.history, "back").mockImplementation(() => {
      window.dispatchEvent(new PopStateEvent("popstate"));
    });
    const pageState: unknown = window.history.state;
    const pageUrl = window.location.href;
    const { result, unmount } = renderHook(() =>
      useUnsavedChangesGuard({ isDirty: true })
    );

    // Back to an entry of the same depth: the browser shows it first.
    popTo(pageState, "/before");
    // The router never sees the Back, and the page's entry is back.
    expect(router).not.toHaveBeenCalled();
    expect(pushState).toHaveBeenCalledWith(pageState, "", pageUrl);
    expect(result.current.confirmationOpen).toBe(true);

    act(() => result.current.discardAndLeave());
    expect(back).toHaveBeenCalledTimes(1);
    expect(router).toHaveBeenCalledTimes(1);

    unmount();
    window.removeEventListener("popstate", router);
  });

  it("undoes a guarded Back by its depth, so history keeps its entries", () => {
    window.history.replaceState({ opalNavigationDepth: 2 }, "", "/page");
    const router = jest.fn();
    window.addEventListener("popstate", router);
    const pushState = jest.spyOn(window.history, "pushState");
    const go = jest.spyOn(window.history, "go").mockImplementation(() => {});
    const { result, unmount } = renderHook(() =>
      useUnsavedChangesGuard({ isDirty: true })
    );

    // Back to the entry at depth 1: the browser changes the entry first.
    popTo({ opalNavigationDepth: 1 }, "/before");
    expect(router).not.toHaveBeenCalled();
    expect(go).toHaveBeenLastCalledWith(1);
    expect(pushState).not.toHaveBeenCalled();
    // The undo's own popstate stays quiet.
    popTo({ opalNavigationDepth: 2 }, "/page");
    expect(router).not.toHaveBeenCalled();

    act(() => result.current.discardAndLeave());
    expect(go).toHaveBeenLastCalledWith(-1);
    // The replayed Back reaches the router.
    popTo({ opalNavigationDepth: 1 }, "/before");
    expect(router).toHaveBeenCalledTimes(1);

    unmount();
    window.removeEventListener("popstate", router);
  });

  it("undoes a guarded Back to the first entry, which has no depth", () => {
    window.history.replaceState({ opalNavigationDepth: 1 }, "", "/page");
    const pushState = jest.spyOn(window.history, "pushState");
    const go = jest.spyOn(window.history, "go").mockImplementation(() => {});
    const { unmount } = renderHook(() =>
      useUnsavedChangesGuard({ isDirty: true })
    );

    popTo(null, "/first");
    expect(go).toHaveBeenLastCalledWith(1);
    expect(pushState).not.toHaveBeenCalled();
    unmount();
  });

  it("gives Back to the outer guard again when an inner guard stops", () => {
    window.history.replaceState({ opalNavigationDepth: 1 }, "", "/page");
    const router = jest.fn();
    window.addEventListener("popstate", router);
    jest.spyOn(window.history, "go").mockImplementation(() => {});
    const outer = renderHook(() => useUnsavedChangesGuard({ isDirty: true }));
    const inner = renderHook(() => useUnsavedChangesGuard({ isDirty: true }));
    inner.unmount();

    popTo(null, "/before");
    // The undo's own popstate opens the outer guard's question.
    popTo({ opalNavigationDepth: 1 }, "/page");
    expect(router).not.toHaveBeenCalled();
    expect(outer.result.current.confirmationOpen).toBe(true);

    outer.unmount();
    window.removeEventListener("popstate", router);
  });

  it("lets a move to a #fragment of the page through", () => {
    window.history.replaceState({ opalNavigationDepth: 1 }, "", "/page");
    const router = jest.fn();
    window.addEventListener("popstate", router);
    const go = jest.spyOn(window.history, "go").mockImplementation(() => {});
    const { result, unmount } = renderHook(() =>
      useUnsavedChangesGuard({ isDirty: true })
    );

    act(() => {
      window.history.pushState(null, "", "/page#section");
      window.dispatchEvent(new PopStateEvent("popstate"));
    });
    expect(router).toHaveBeenCalledTimes(1);
    expect(go).not.toHaveBeenCalled();
    expect(result.current.confirmationOpen).toBe(false);

    unmount();
    window.removeEventListener("popstate", router);
  });
});
