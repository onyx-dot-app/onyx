/**
 * @jest-environment jsdom
 */
import { render, screen, waitFor } from "@tests/setup/test-utils";
import OAuthFinishing from "@/app/auth/oauth/finishing/OAuthFinishing";

const mockGo = jest.fn();
const mockLoad = jest.fn();

jest.mock("@opal/navigation", () => ({
  ...jest.requireActual<typeof import("@opal/navigation")>("@opal/navigation"),
  useNavigation: () => ({ go: mockGo, load: mockLoad }),
  useSearchParams: () => new URLSearchParams({ attempt: "attempt-1" }),
}));

jest.mock("@/components/auth/AuthFlowContainer", () => ({
  __esModule: true,
  default: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));

function answer(status: number, body: unknown): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
  } as Response;
}

beforeEach(() => {
  mockGo.mockReset();
  mockLoad.mockReset();
});

afterEach(() => {
  jest.restoreAllMocks();
});

describe("OAuthFinishing", () => {
  test("runs the callback once for JSON and goes where it says", async () => {
    const fetchMock = jest
      .spyOn(global, "fetch")
      .mockResolvedValue(
        answer(200, { location: "https://onyx.example.com/app" })
      );

    const { rerender } = render(<OAuthFinishing />);
    rerender(<OAuthFinishing />);

    await waitFor(() =>
      expect(mockLoad).toHaveBeenCalledWith("https://onyx.example.com/app", {
        replace: true,
      })
    );
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0] ?? [];
    expect(url).toBe("/auth/oauth/callback?attempt=attempt-1");
    expect(new Headers(init?.headers).get("accept")).toBe("application/json");
  });

  test("says the workspace is being set up while it runs", async () => {
    jest
      .spyOn(global, "fetch")
      .mockImplementation(() => new Promise<Response>(() => {}));

    render(<OAuthFinishing />);

    expect(
      await screen.findByText("Setting up your workspace")
    ).toBeInTheDocument();
  });

  test("a gateway timeout opens the still-building page", async () => {
    jest.spyOn(global, "fetch").mockResolvedValue(answer(504, null));

    render(<OAuthFinishing />);

    await waitFor(() =>
      expect(mockGo).toHaveBeenCalledWith(
        "/auth/error?error=PLAYGROUND_STILL_BUILDING",
        { replace: true }
      )
    );
    expect(mockLoad).not.toHaveBeenCalled();
  });
});
