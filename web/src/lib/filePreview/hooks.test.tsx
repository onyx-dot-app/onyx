import { act, renderHook, waitFor } from "@tests/setup/test-utils";
import {
  prefetchChatFilePreview,
  useChatFilePreview,
} from "@/lib/filePreview/hooks";
import {
  convertChatFilePreview,
  loadChatFilePreview,
  type ChatFilePreviewData,
} from "@/lib/filePreview/loadChatFilePreview";

jest.mock("@/lib/filePreview/loadChatFilePreview", () => ({
  loadChatFilePreview: jest.fn(),
  convertChatFilePreview: jest.fn(),
}));

function markdown(fileId: string): ChatFilePreviewData {
  return {
    kind: "markdown",
    name: "Plan.md",
    mimeType: "text/markdown",
    text: `Text of ${fileId}`,
    size: 10,
  };
}

const load = jest.mocked(loadChatFilePreview);
const convert = jest.mocked(convertChatFilePreview);

/** The signal of the `index`th call of `mock`. */
function signalOf(mock: jest.Mock, index: number): AbortSignal {
  const signal = mock.mock.calls[index]?.[2];
  if (!(signal instanceof AbortSignal)) throw new Error("No signal");
  return signal;
}

beforeEach(() => {
  load.mockReset();
  convert.mockReset();
  load.mockImplementation(async (fileId) => markdown(fileId));
});

describe("prefetchChatFilePreview", () => {
  it("gives its load to the next preview of the file", async () => {
    prefetchChatFilePreview("blob-prefetched", "Plan.md");
    expect(load).toHaveBeenCalledTimes(1);

    const { result } = renderHook(() =>
      useChatFilePreview("blob-prefetched", "Plan.md")
    );

    await waitFor(() =>
      expect(result.current.data).toEqual(markdown("blob-prefetched"))
    );
    expect(load).toHaveBeenCalledTimes(1);
  });

  it("is used once: a later preview loads again", async () => {
    prefetchChatFilePreview("blob-once", "Plan.md");
    const first = renderHook(() => useChatFilePreview("blob-once", "Plan.md"));
    await waitFor(() => expect(first.result.current.data).toBeDefined());
    first.unmount();

    const second = renderHook(() => useChatFilePreview("blob-once", "Plan.md"));
    await waitFor(() => expect(second.result.current.data).toBeDefined());
    expect(load).toHaveBeenCalledTimes(2);
  });

  it("is not used for another name, which can parse another way", async () => {
    prefetchChatFilePreview("blob-renamed", "Plan.md");
    const { result } = renderHook(() =>
      useChatFilePreview("blob-renamed", "Plan.txt")
    );

    await waitFor(() => expect(result.current.data).toBeDefined());
    expect(load).toHaveBeenCalledTimes(2);
    expect(load).toHaveBeenLastCalledWith(
      "blob-renamed",
      "Plan.txt",
      expect.any(AbortSignal),
      {}
    );
  });
});

describe("closing a preview", () => {
  it("stops the download of a prefetched load that the preview took", async () => {
    load.mockImplementation(() => new Promise(() => undefined));
    prefetchChatFilePreview("blob-closed", "Plan.md");
    const { unmount } = renderHook(() =>
      useChatFilePreview("blob-closed", "Plan.md")
    );
    const signal = signalOf(load, 0);
    unmount();

    await waitFor(() => expect(signal.aborted).toBe(true));
    expect(load).toHaveBeenCalledTimes(1);
  });

  it("stops each earlier download, not only the newest", async () => {
    load.mockImplementation(() => new Promise(() => undefined));
    prefetchChatFilePreview("blob-v2", "Plan.md");
    const { rerender, unmount } = renderHook(
      ({ fileId }) =>
        useChatFilePreview(fileId, "Plan.md", { keepPreviousData: true }),
      { initialProps: { fileId: "blob-v1" } }
    );
    const prefetched = signalOf(load, 0);
    const first = signalOf(load, 1);
    rerender({ fileId: "blob-v2" });
    expect(first.aborted).toBe(true);
    expect(prefetched.aborted).toBe(false);
    rerender({ fileId: "blob-v3" });
    expect(prefetched.aborted).toBe(true);
    unmount();

    await waitFor(() => expect(signalOf(load, 2).aborted).toBe(true));
  });

  it("stops a conversion that is still running", async () => {
    convert.mockImplementation(() => new Promise(() => undefined));
    const { result, unmount } = renderHook(() =>
      useChatFilePreview("blob-converting", "deck.pptx")
    );
    await waitFor(() => expect(result.current.data).toBeDefined());
    act(() => void result.current.convert());
    const signal = signalOf(convert, 0);
    unmount();

    await waitFor(() => expect(signal.aborted).toBe(true));
  });
});
