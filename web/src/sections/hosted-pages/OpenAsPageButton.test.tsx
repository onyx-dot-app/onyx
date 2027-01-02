import { act, fireEvent, render, screen } from "@tests/setup/test-utils";
import { mockFetch } from "@tests/setup/integrationTestUtils";
import { toast } from "@opal/layouts";
import { useIsHostedPage } from "@/lib/hostedPages/hooks";
import { OpenAsPageButton } from "@/sections/hosted-pages/OpenAsPageButton";

const ARTIFACT_ID = "5b1d2c3e-0000-4000-8000-000000000000";
const PAGE_LINK = `/artifacts/${ARTIFACT_ID}`;

const mockGo = jest.fn();
const mockNavigation = { go: mockGo };
jest.mock("@opal/navigation", () => ({
  ...jest.requireActual<typeof import("@opal/navigation")>("@opal/navigation"),
  useNavigation: () => mockNavigation,
}));

describe("OpenAsPageButton", () => {
  let fetchMock: jest.SpiedFunction<typeof fetch>;
  let tab: { location: { href: string }; close: jest.Mock };

  beforeEach(() => {
    mockGo.mockClear();
    fetchMock = jest.spyOn(global, "fetch");
    tab = { location: { href: "about:blank" }, close: jest.fn() };
  });

  afterEach(() => jest.restoreAllMocks());

  async function click() {
    render(<OpenAsPageButton artifactId={ARTIFACT_ID} />);
    await act(async () => {
      fireEvent.click(
        screen.getByRole("button", { name: "Open as published artifact" })
      );
    });
  }

  test("hosts the file, then opens its page in the tab that the click opened", async () => {
    const open = jest
      .spyOn(window, "open")
      .mockReturnValue(tab as unknown as Window);
    fetchMock.mockResolvedValueOnce(new Response("null", { status: 200 }));
    await click();
    expect(open).toHaveBeenCalledWith("about:blank", "_blank");
    expect(fetchMock).toHaveBeenCalledWith(
      `/api/chat/artifacts/${ARTIFACT_ID}/page`,
      { method: "PUT" }
    );
    expect(tab.location.href).toBe(PAGE_LINK);
    expect(mockGo).not.toHaveBeenCalled();
  });

  test("opens the page in place when the browser blocks the new tab", async () => {
    jest.spyOn(window, "open").mockReturnValue(null);
    fetchMock.mockResolvedValueOnce(new Response("null", { status: 200 }));
    await click();
    expect(mockGo).toHaveBeenCalledWith(PAGE_LINK);
  });

  test("a file that cannot be a page closes the tab and gives the server's reason", async () => {
    const toastError = jest.spyOn(toast, "error");
    jest.spyOn(window, "open").mockReturnValue(tab as unknown as Window);
    const detail = "An artifact can have at most 5 MiB.";
    fetchMock.mockResolvedValueOnce(
      new Response(JSON.stringify({ detail }), { status: 400 })
    );
    await click();
    expect(tab.close).toHaveBeenCalledTimes(1);
    expect(tab.location.href).toBe("about:blank");
    expect(toastError).toHaveBeenCalledWith(detail);
    expect(
      screen.getByRole("button", { name: "Open as published artifact" })
    ).toBeEnabled();
  });

  test("marks the file hosted for the panel, with no second read", async () => {
    jest.spyOn(window, "open").mockReturnValue(null);
    const routes = mockFetch({
      [`/api/chat/artifacts/${ARTIFACT_ID}/page`]: { hosted: false },
      [`PUT /api/chat/artifacts/${ARTIFACT_ID}/page`]: null,
    });
    render(
      <>
        <OpenAsPageButton artifactId={ARTIFACT_ID} />
        <HostedProbe />
      </>
    );
    await act(async () => {});
    expect(screen.getByTestId("hosted")).toHaveTextContent("false");

    await act(async () => {
      fireEvent.click(
        screen.getByRole("button", { name: "Open as published artifact" })
      );
    });
    expect(screen.getByTestId("hosted")).toHaveTextContent("true");
    expect(routes).toHaveBeenCalledTimes(2);
  });
});

function HostedProbe() {
  return (
    <span data-testid="hosted">{String(useIsHostedPage(ARTIFACT_ID))}</span>
  );
}
