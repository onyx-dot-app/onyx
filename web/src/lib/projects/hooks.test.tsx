import type { ReactNode } from "react";
import { SWRConfig } from "swr";
import { renderHook, waitFor } from "@testing-library/react";
import { useProjectTokenCount } from "@/lib/projects/hooks";

const mockGetProjectTokenCount = jest.fn<Promise<number>, [number]>();
jest.mock("@/lib/projects/svc", () => ({
  getProjectTokenCount: (projectId: number) =>
    mockGetProjectTokenCount(projectId),
}));

function wrapper({ children }: { children: ReactNode }) {
  return (
    <SWRConfig
      value={{
        provider: () => new Map(),
        dedupingInterval: 0,
        shouldRetryOnError: false,
      }}
    >
      {children}
    </SWRConfig>
  );
}

describe("useProjectTokenCount", () => {
  afterEach(() => mockGetProjectTokenCount.mockReset());

  test("a failed fetch for another project shows 0, not the last count", async () => {
    mockGetProjectTokenCount.mockImplementation(async (projectId) => {
      if (projectId === 1) return 500;
      throw new TypeError("Failed to fetch");
    });
    const { result, rerender } = renderHook(
      ({ projectId }: { projectId: number | null }) =>
        useProjectTokenCount(projectId, []),
      { wrapper, initialProps: { projectId: 1 } }
    );
    await waitFor(() => expect(result.current).toBe(500));

    rerender({ projectId: 2 });
    await waitFor(() =>
      expect(mockGetProjectTokenCount).toHaveBeenCalledWith(2)
    );
    await waitFor(() => expect(result.current).toBe(0));
  });

  test("no project shows 0 and fetches nothing", () => {
    const { result } = renderHook(() => useProjectTokenCount(null, []), {
      wrapper,
    });
    expect(result.current).toBe(0);
    expect(mockGetProjectTokenCount).not.toHaveBeenCalled();
  });
});
