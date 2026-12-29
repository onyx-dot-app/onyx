import {
  act,
  render,
  screen,
  setupUser,
  within,
} from "@tests/setup/test-utils";
import type { HostedPageView } from "@onyx-ai/shared/api";
import { toast } from "@opal/layouts";
import { copyText } from "@opal/utils";
import HostedPage from "@/sections/hosted-pages/HostedPage";

jest.mock("@opal/utils", () => ({
  ...jest.requireActual<typeof import("@opal/utils")>("@opal/utils"),
  copyText: jest.fn(() => Promise.resolve()),
}));

const ARTIFACT_ID = "5b1d2c3e-0000-4000-8000-000000000000";
const PAGE: HostedPageView = {
  artifact_id: ARTIFACT_ID,
  chat_id: "chat-1",
  name: "dashboard.html",
  title: "Sales dashboard",
  version: 3,
  html: "<!DOCTYPE html><h1>Sales</h1>",
  owner_email: "ana@example.com",
  role: "OWNER",
  has_shares: false,
};
const UNAVAILABLE = "This page is not available";

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status });
}

describe("HostedPage", () => {
  let fetchMock: jest.SpiedFunction<typeof fetch>;

  beforeEach(() => {
    fetchMock = jest.spyOn(global, "fetch");
    jest.mocked(copyText).mockClear();
  });

  afterEach(() => jest.restoreAllMocks());

  async function renderPage(response: Response) {
    fetchMock.mockResolvedValueOnce(response);
    // A page that runs reports its open.
    if (response.ok) fetchMock.mockResolvedValueOnce(json(null));
    const view = render(<HostedPage artifactId={ARTIFACT_ID} />);
    await act(async () => {});
    return view;
  }

  const bar = () => within(screen.getByTestId("hosted-page-bar"));

  async function selectOption(name: string) {
    const user = setupUser();
    await user.click(bar().getByRole("button", { name: "Page options" }));
    await user.click(await screen.findByRole("menuitem", { name }));
  }

  test("shows the page's name, version and ways out in the bar over its frame", async () => {
    await renderPage(json(PAGE));
    expect(fetchMock).toHaveBeenCalledWith(`/api/chat/pages/${ARTIFACT_ID}`);
    expect(fetchMock).toHaveBeenLastCalledWith(
      `/api/chat/pages/${ARTIFACT_ID}/open`,
      { method: "POST" }
    );
    expect(bar().getByText("Sales dashboard")).toBeVisible();
    expect(bar().getByText("Version 3")).toBeVisible();
    expect(bar().getByRole("link", { name: "Home" })).toHaveAttribute(
      "href",
      "/app"
    );
    expect(bar().getByRole("link", { name: "Open chat" })).toHaveAttribute(
      "href",
      `/app?chatId=chat-1&artifactId=${ARTIFACT_ID}`
    );
    const frame = document.querySelector("iframe");
    expect(frame).toHaveAttribute("title", "Sales dashboard");
    expect(frame).toHaveAttribute("sandbox", "allow-scripts");
    // The wrapper that only a page's document has
    expect(frame?.getAttribute("srcdoc")).toContain("frame.srcdoc = page");
  });

  test("a shared user has no way to the chat and cannot stop the hosting", async () => {
    const shared: HostedPageView = { ...PAGE, chat_id: null, role: "VIEWER" };
    await renderPage(json(shared));
    expect(bar().getByText("Sales dashboard")).toBeVisible();
    expect(bar().queryByRole("link", { name: "Open chat" })).toBeNull();
    await setupUser().click(
      bar().getByRole("button", { name: "Page options" })
    );
    expect(
      await screen.findByRole("menuitem", { name: "Copy link" })
    ).toBeVisible();
    expect(screen.queryByRole("menuitem", { name: "Stop hosting" })).toBeNull();
  });

  test("a page that is not hosted, or of another user, is not available", async () => {
    await renderPage(json({ detail: "Page not found" }, 404));
    // Only a page that runs counts as opened.
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(screen.getByText(UNAVAILABLE)).toBeVisible();
    expect(
      screen.getByText("It is not hosted, or you do not have access to it.")
    ).toBeVisible();
    expect(screen.queryByText("Page not found")).toBeNull();
    expect(document.querySelector("iframe")).toBeNull();
    // The whole window is the page's, so the bar keeps the way back.
    expect(bar().getByRole("link", { name: "Home" })).toBeVisible();
  });

  test("a refusal that only the owner gets says why", async () => {
    const detail = "A hosted page can have at most 5 MiB.";
    await renderPage(json({ detail }, 400));
    expect(screen.getByText(UNAVAILABLE)).toBeVisible();
    expect(screen.getByText(detail)).toBeVisible();
  });

  test("Copy link copies the page's full address", async () => {
    const toastSuccess = jest.spyOn(toast, "success");
    await renderPage(json(PAGE));
    await selectOption("Copy link");
    expect(copyText).toHaveBeenCalledWith(
      `${window.location.origin}/pages/${ARTIFACT_ID}`
    );
    expect(toastSuccess).toHaveBeenCalledWith("Link copied");
  });

  test("a copy that the browser refuses says so", async () => {
    const toastError = jest.spyOn(toast, "error");
    jest.mocked(copyText).mockRejectedValueOnce(new Error("denied"));
    await renderPage(json(PAGE));
    await selectOption("Copy link");
    await act(async () => {});
    expect(toastError).toHaveBeenCalledWith("Could not copy the link.");
  });

  test("names the browser tab after the page, until its hosting stops", async () => {
    await renderPage(json(PAGE));
    expect(document.title).toBe("Sales dashboard | Onyx");
    fetchMock.mockResolvedValueOnce(json(null));
    await selectOption("Stop hosting");
    expect(await screen.findByText(UNAVAILABLE)).toBeVisible();
    expect(document.title).toBe("Onyx");
  });

  test("Stop hosting ends the hosting and closes the page", async () => {
    await renderPage(json(PAGE));
    fetchMock.mockResolvedValueOnce(json(null));
    await selectOption("Stop hosting");
    expect(fetchMock).toHaveBeenLastCalledWith(
      `/api/chat/artifacts/${ARTIFACT_ID}/page`,
      { method: "DELETE" }
    );
    expect(await screen.findByText(UNAVAILABLE)).toBeVisible();
    expect(document.querySelector("iframe")).toBeNull();
  });

  test("a stop that fails says so and keeps the page open", async () => {
    const toastError = jest.spyOn(toast, "error");
    await renderPage(json(PAGE));
    fetchMock.mockResolvedValueOnce(json({ detail: "" }, 500));
    await selectOption("Stop hosting");
    await act(async () => {});
    expect(toastError).toHaveBeenCalledWith(
      "Could not stop hosting the page. Try again."
    );
    expect(document.querySelector("iframe")).not.toBeNull();
    expect(bar().getByRole("button", { name: "Page options" })).toBeEnabled();
  });
});
