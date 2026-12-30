import { beforeEach, describe, expect, it, jest } from "@jest/globals";
import * as WebBrowser from "expo-web-browser";

import { documentTarget, openSource, openUrl } from "@/chat/openSource";
import { toast } from "@/hooks/useToast";

import { makeSearchDoc } from "./fixtures";

jest.mock("expo-web-browser", () => ({
  openBrowserAsync: jest.fn(() => Promise.resolve()),
}));

jest.mock("@/api/config", () => ({
  getInstanceUrl: () => "https://onyx.example",
}));

jest.mock("@/hooks/useToast", () => ({
  toast: Object.assign(jest.fn(), {
    info: jest.fn(),
    error: jest.fn(),
    success: jest.fn(),
    warning: jest.fn(),
    dismiss: jest.fn(),
    clearAll: jest.fn(),
  }),
}));

beforeEach(() => {
  jest.clearAllMocks();
});

describe("documentTarget", () => {
  it("routes a linked doc to the browser", () => {
    expect(documentTarget(makeSearchDoc({ link: "https://a.com" }))).toEqual({
      kind: "browser",
      url: "https://a.com",
    });
  });

  it("routes a file doc (no link) to file", () => {
    expect(
      documentTarget(makeSearchDoc({ link: null, file_id: "f1" })),
    ).toEqual({ kind: "file", fileId: "f1" });
  });

  it("routes a doc with neither link nor file to none", () => {
    expect(
      documentTarget(makeSearchDoc({ link: null, file_id: null })),
    ).toEqual({ kind: "none" });
  });

  it("treats a non-http link as not browsable", () => {
    expect(
      documentTarget(makeSearchDoc({ link: "ftp://x", file_id: null })),
    ).toEqual({ kind: "none" });
  });
});

describe("openSource", () => {
  it("opens a linked doc in the in-app browser", () => {
    openSource(makeSearchDoc({ link: "https://a.com" }));
    expect(WebBrowser.openBrowserAsync).toHaveBeenCalledWith("https://a.com");
  });

  it("toasts for a file doc with no link", () => {
    openSource(makeSearchDoc({ link: null, file_id: "f1" }));
    expect(WebBrowser.openBrowserAsync).not.toHaveBeenCalled();
    expect(toast.info).toHaveBeenCalledTimes(1);
  });
});

describe("openUrl", () => {
  const PAGE = "5b1d2c3e-0000-4000-8000-000000000000";

  it("opens a hosted page's link in the in-app browser", () => {
    openUrl(`https://onyx.example/artifacts/${PAGE}`);
    expect(WebBrowser.openBrowserAsync).toHaveBeenCalledWith(
      `https://onyx.example/artifacts/${PAGE}`,
    );
  });

  it("opens a hosted page's path on the Onyx server", () => {
    openUrl(`/artifacts/${PAGE}`);
    expect(WebBrowser.openBrowserAsync).toHaveBeenCalledWith(
      `https://onyx.example/artifacts/${PAGE}`,
    );
  });

  it.each([
    "/app/settings",
    "/artifacts/",
    `/artifacts/${PAGE}/open`,
    `/app/artifacts/${PAGE}`,
    `/pages/${PAGE}`,
    "onyx://x",
  ])("does not open %s", (url) => {
    openUrl(url);
    expect(WebBrowser.openBrowserAsync).not.toHaveBeenCalled();
  });
});
