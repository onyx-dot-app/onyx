import { act, fireEvent, render, screen } from "@tests/setup/test-utils";
import type { HostedPageView } from "@onyx-ai/shared/api";
import { toast } from "@opal/layouts";
import HostedPage from "@/sections/hosted-pages/HostedPage";

const ARTIFACT_ID = "5b1d2c3e-0000-4000-8000-000000000000";
const PAGE: HostedPageView = {
  artifact_id: ARTIFACT_ID,
  name: "dashboard.html",
  title: "Sales dashboard",
  version: 3,
  html: "<!DOCTYPE html><h1>Sales</h1>",
};
const UNAVAILABLE = "This page is not available";

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status });
}

describe("HostedPage", () => {
  let fetchMock: jest.SpiedFunction<typeof fetch>;

  beforeEach(() => {
    fetchMock = jest.spyOn(global, "fetch");
  });

  afterEach(() => jest.restoreAllMocks());

  async function renderPage(response: Response) {
    fetchMock.mockResolvedValueOnce(response);
    const view = render(<HostedPage artifactId={ARTIFACT_ID} />);
    await act(async () => {});
    return view;
  }

  test("shows the page's name over its frame", async () => {
    await renderPage(json(PAGE));
    expect(fetchMock).toHaveBeenCalledWith(`/api/chat/pages/${ARTIFACT_ID}`);
    expect(screen.getByTestId("hosted-page-header")).toHaveTextContent(
      "Sales dashboard"
    );
    const frame = document.querySelector("iframe");
    expect(frame).toHaveAttribute("title", "Sales dashboard");
    expect(frame).toHaveAttribute("sandbox", "allow-scripts");
    // The wrapper that only a page's document has
    expect(frame?.getAttribute("srcdoc")).toContain("frame.srcdoc = page");
  });

  test("a page that is not hosted, or of another user, is not available", async () => {
    await renderPage(json({ detail: "Page not found" }, 404));
    expect(screen.getByText(UNAVAILABLE)).toBeVisible();
    expect(
      screen.getByText("It is not hosted, or you do not have access to it.")
    ).toBeVisible();
    expect(screen.queryByText("Page not found")).toBeNull();
    expect(document.querySelector("iframe")).toBeNull();
  });

  test("a refusal that only the owner gets says why", async () => {
    const detail = "A hosted page can have at most 5 MiB.";
    await renderPage(json({ detail }, 400));
    expect(screen.getByText(UNAVAILABLE)).toBeVisible();
    expect(screen.getByText(detail)).toBeVisible();
  });

  test("Stop hosting ends the hosting and closes the page", async () => {
    await renderPage(json(PAGE));
    fetchMock.mockResolvedValueOnce(json(null));
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Stop hosting" }));
    });
    expect(fetchMock).toHaveBeenLastCalledWith(
      `/api/chat/artifacts/${ARTIFACT_ID}/page`,
      { method: "DELETE" }
    );
    expect(screen.getByText(UNAVAILABLE)).toBeVisible();
    expect(document.querySelector("iframe")).toBeNull();
  });

  test("a stop that fails says so and keeps the page open", async () => {
    const toastError = jest.spyOn(toast, "error");
    await renderPage(json(PAGE));
    fetchMock.mockResolvedValueOnce(json({ detail: "" }, 500));
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Stop hosting" }));
    });
    expect(toastError).toHaveBeenCalledWith(
      "Could not stop hosting the page. Try again."
    );
    expect(document.querySelector("iframe")).not.toBeNull();
    expect(screen.getByRole("button", { name: "Stop hosting" })).toBeEnabled();
  });
});
