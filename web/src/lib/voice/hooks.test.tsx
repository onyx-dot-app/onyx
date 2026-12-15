import { act, renderHook, waitFor } from "@tests/setup/test-utils";
import { useMicBlocked } from "@/lib/voice/hooks";

function mockPermission(state: PermissionState) {
  const status = { state, onchange: null as ((event: Event) => void) | null };
  Object.defineProperty(navigator, "permissions", {
    configurable: true,
    value: { query: jest.fn().mockResolvedValue(status) },
  });
  return status;
}

test("is blocked only when the user blocked the site, and follows a change", async () => {
  const status = mockPermission("denied");
  const { result } = renderHook(() => useMicBlocked());
  await waitFor(() => expect(result.current).toBe(true));

  act(() => {
    status.state = "granted";
    status.onchange?.(new Event("change"));
  });
  expect(result.current).toBe(false);
});

test("is not blocked before the browser has asked", async () => {
  mockPermission("prompt");
  const { result } = renderHook(() => useMicBlocked());
  await act(async () => {});
  expect(result.current).toBe(false);
});

test("is not blocked when the browser cannot tell", async () => {
  Object.defineProperty(navigator, "permissions", {
    configurable: true,
    value: { query: jest.fn().mockRejectedValue(new TypeError("unknown")) },
  });
  const { result } = renderHook(() => useMicBlocked());
  await act(async () => {});
  expect(result.current).toBe(false);
});
