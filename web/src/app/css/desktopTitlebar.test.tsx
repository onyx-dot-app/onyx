import { readFileSync } from "node:fs";
import path from "node:path";

const SCRIPT = readFileSync(
  path.join(__dirname, "../../../../desktop/src-tauri/src/desktop_chrome.js"),
  "utf8"
);

function chromeState() {
  return {
    style: document.getElementById("onyx-desktop-chrome") !== null,
    attribute: document.documentElement.getAttribute("data-onyx-fullscreen"),
  };
}

// desktop-titlebar.css matches the attribute to know that the macOS app's
// style is on the page.
it("the macOS app's script sets data-onyx-fullscreen with its style", () => {
  expect(chromeState()).toEqual({ style: false, attribute: null });

  window.eval(SCRIPT);
  document.dispatchEvent(new Event("DOMContentLoaded"));
  expect(chromeState()).toEqual({ style: true, attribute: "false" });

  window.eval("window.__onyxDesktop.sync(1, true)");
  expect(chromeState()).toEqual({ style: true, attribute: "true" });
});
