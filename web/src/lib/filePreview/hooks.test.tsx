import { renderHook, waitFor } from "@tests/setup/test-utils";
import {
  prefetchChatFilePreview,
  useChatFilePreview,
} from "@/lib/filePreview/hooks";
import {
  loadChatFilePreview,
  type ChatFilePreviewData,
} from "@/lib/filePreview/loadChatFilePreview";

jest.mock("@/lib/filePreview/loadChatFilePreview", () => ({
  loadChatFilePreview: jest.fn(),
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

beforeEach(() => {
  load.mockReset();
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
