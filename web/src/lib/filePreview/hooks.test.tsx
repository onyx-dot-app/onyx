import { act, renderHook, waitFor } from "@tests/setup/test-utils";
import { useChatFilePreview } from "@/lib/filePreview/hooks";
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

describe("closing a preview", () => {
  it("stops each earlier download, not only the newest", async () => {
    load.mockImplementation(() => new Promise(() => undefined));
    const { rerender, unmount } = renderHook(
      ({ fileId }) =>
        useChatFilePreview(fileId, "Plan.md", { keepPreviousData: true }),
      { initialProps: { fileId: "blob-v1" } }
    );
    rerender({ fileId: "blob-v2" });
    expect(signalOf(load, 0).aborted).toBe(true);
    expect(signalOf(load, 1).aborted).toBe(false);
    unmount();

    await waitFor(() => expect(signalOf(load, 1).aborted).toBe(true));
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
