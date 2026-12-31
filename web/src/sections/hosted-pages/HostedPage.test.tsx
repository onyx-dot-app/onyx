import {
  act,
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import type { HostedPageView } from "@onyx-ai/shared/api";
import { toast } from "@opal/layouts";
import { Navigation } from "@opal/navigation";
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
  updated_at: new Date(Date.now() - 2 * 60 * 60 * 1000).toISOString(),
  html: "<!DOCTYPE html><h1>Sales</h1>",
};
const UNAVAILABLE = "This artifact is not available";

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
    await user.click(bar().getByRole("button", { name: "Artifact options" }));
    await user.click(await screen.findByRole("menuitem", { name }));
  }

  // Delete asks first: this opens the question and gives its dialog.
  async function askToStop() {
    await selectOption("Delete");
    return within(await screen.findByRole("dialog"));
  }

  async function stopHosting() {
    const dialog = await askToStop();
    await setupUser().click(dialog.getByRole("button", { name: "Delete" }));
  }

  test("shows the page's name, last change and ways out in the bar over its frame", async () => {
    await renderPage(json(PAGE));
    expect(fetchMock).toHaveBeenCalledWith(`/api/chat/pages/${ARTIFACT_ID}`);
    expect(fetchMock).toHaveBeenLastCalledWith(
      `/api/chat/pages/${ARTIFACT_ID}/open`,
      { method: "POST" }
    );
    expect(bar().getByText("Sales dashboard")).toBeVisible();
    expect(bar().getByText("Updated 2 hours ago")).toBeVisible();
    expect(bar().queryByText(/Version/)).toBeNull();
    expect(bar().getByRole("link", { name: "Home" })).toHaveAttribute(
      "href",
      "/app"
    );
    // The chat is one step away, in the menu beside the name.
    expect(bar().queryByRole("link", { name: "Open chat" })).toBeNull();
    await setupUser().click(
      bar().getByRole("button", { name: "Artifact options" })
    );
    expect(
      await screen.findByRole("menuitem", { name: "Open chat" })
    ).toHaveAttribute("href", `/app?chatId=chat-1&artifactId=${ARTIFACT_ID}`);
    const frame = document.querySelector("iframe");
    expect(frame).toHaveAttribute("title", "Sales dashboard");
    expect(frame).toHaveAttribute("sandbox", "allow-scripts");
    // The wrapper that only a page's document has
    expect(frame?.getAttribute("srcdoc")).toContain("frame.srcdoc = page");
  });

  test("Refresh reads the page again and starts its newest version", async () => {
    await renderPage(json(PAGE));
    const first = document.querySelector("iframe");
    fetchMock.mockImplementation(async (url) =>
      url === `/api/chat/pages/${ARTIFACT_ID}`
        ? json({ ...PAGE, html: "<p>Newer</p>" })
        : json(null)
    );
    await setupUser().click(bar().getByRole("button", { name: "Refresh" }));
    await waitFor(() =>
      expect(
        document.querySelector("iframe")?.getAttribute("srcdoc")
      ).toContain("Newer")
    );
    expect(document.querySelector("iframe")).not.toBe(first);
  });

  test("a page that is not hosted, or of another user, is not available", async () => {
    await renderPage(json({ detail: "Artifact not found" }, 404));
    // Only a page that runs counts as opened.
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(screen.getByText(UNAVAILABLE)).toBeVisible();
    expect(
      screen.getByText("It is not published, or you do not have access to it.")
    ).toBeVisible();
    expect(screen.queryByText("Artifact not found")).toBeNull();
    expect(document.querySelector("iframe")).toBeNull();
    // The whole window is the page's, so the bar keeps the way back.
    expect(bar().getByRole("link", { name: "Home" })).toBeVisible();
  });

  test("a refusal that only the owner gets says why", async () => {
    const detail = "An artifact can have at most 5 MiB.";
    await renderPage(json({ detail }, 400));
    expect(screen.getByText(UNAVAILABLE)).toBeVisible();
    expect(screen.getByText(detail)).toBeVisible();
  });

  test("Copy link copies the page's full address", async () => {
    const toastSuccess = jest.spyOn(toast, "success");
    await renderPage(json(PAGE));
    await selectOption("Copy link");
    expect(copyText).toHaveBeenCalledWith(
      `${window.location.origin}/artifacts/${ARTIFACT_ID}`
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
    await stopHosting();
    expect(await screen.findByText(UNAVAILABLE)).toBeVisible();
    expect(document.title).toBe("Onyx");
  });

  test("Delete says what it deletes and what stays, and waits for the answer", async () => {
    await renderPage(json(PAGE));
    const dialog = await askToStop();
    expect(
      dialog.getByText(
        "The artifact's link stops working for everyone, its shares, comments, saved data and pins are deleted, and its file stays in your chat."
      )
    ).toBeVisible();
    // The page and its open: no stop goes out before the answer.
    expect(fetchMock).toHaveBeenCalledTimes(2);

    await setupUser().click(dialog.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(document.querySelector("iframe")).not.toBeNull();
  });

  test("a confirmed Delete ends the hosting, closes the page and goes home", async () => {
    const go = jest
      .spyOn(Navigation.prototype, "go")
      .mockImplementation(() => {});
    await renderPage(json(PAGE));
    fetchMock.mockResolvedValueOnce(json(null));
    await stopHosting();
    expect(fetchMock).toHaveBeenLastCalledWith(
      `/api/chat/artifacts/${ARTIFACT_ID}/page`,
      { method: "DELETE" }
    );
    expect(await screen.findByText(UNAVAILABLE)).toBeVisible();
    expect(document.querySelector("iframe")).toBeNull();
    expect(go).toHaveBeenCalledWith("/app");
  });

  test("a stop that fails says so and keeps the page open", async () => {
    const go = jest
      .spyOn(Navigation.prototype, "go")
      .mockImplementation(() => {});
    const toastError = jest.spyOn(toast, "error");
    await renderPage(json(PAGE));
    fetchMock.mockResolvedValueOnce(json({ detail: "" }, 500));
    await stopHosting();
    await act(async () => {});
    expect(toastError).toHaveBeenCalledWith(
      "Could not delete the artifact. Try again."
    );
    expect(document.querySelector("iframe")).not.toBeNull();
    expect(
      bar().getByRole("button", { name: "Artifact options" })
    ).toBeEnabled();
    expect(go).not.toHaveBeenCalled();
  });
});
