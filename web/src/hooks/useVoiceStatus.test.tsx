import { renderHook } from "@testing-library/react";
import useSWR from "swr";
import { useVoiceStatus } from "@/hooks/useVoiceStatus";

jest.mock("swr", () => ({ __esModule: true, default: jest.fn() }));

const status = { stt_enabled: true, tts_enabled: true, tts_max_speed: 1.5 };

function mockStatus(
  data: typeof status | undefined,
  isLoading: boolean,
  error?: Error
) {
  jest.mocked(useSWR).mockReturnValue({
    data,
    error,
    isLoading,
    isValidating: false,
    mutate: jest.fn(),
  });
}

it("withholds the speed limit until status loads, then uses the provider limit", () => {
  mockStatus(undefined, true);
  const { result, rerender } = renderHook(() => useVoiceStatus());
  expect(result.current.isLoading).toBe(true);
  expect(result.current.ttsMaxSpeed).toBeUndefined();
  mockStatus(status, false);
  rerender();
  expect(result.current.ttsMaxSpeed).toBe(1.5);
});

it("withholds a cached speed limit when status fails", () => {
  mockStatus(status, false, new Error("Status unavailable"));
  const { result } = renderHook(() => useVoiceStatus());
  expect(result.current.ttsMaxSpeed).toBeUndefined();
});

it.each([NaN, Infinity, -1, 0])(
  "rejects an invalid speed limit: %s",
  (limit) => {
    mockStatus({ ...status, tts_max_speed: limit }, false);
    const { result } = renderHook(() => useVoiceStatus());
    expect(result.current.ttsMaxSpeed).toBeUndefined();
  }
);
