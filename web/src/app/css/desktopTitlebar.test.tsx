import { readFileSync } from "node:fs";
import path from "node:path";

const SCRIPT = readFileSync(
  path.join(__dirname, "../../../../desktop/src-tauri/src/desktop_chrome.js"),
  "utf8"
);
const CSS = readFileSync(path.join(__dirname, "desktop-titlebar.css"), "utf8");

const root = document.documentElement;

function railVisibility(): string {
  const rail = document.querySelector(".opal-sidebar-root__rail")!;
  return getComputedStyle(rail).visibility;
}

// The macOS app's script hides each folded sidebar inner, and the rail is
// always folded. desktop-titlebar.css shows the rail again.
it("the rail stays visible in the macOS app, also when React builds the document again", () => {
  document.body.innerHTML = `
    <div class="opal-sidebar-root__column" data-railed="true">
      <div class="opal-sidebar-root__inner opal-sidebar-root__rail" data-folded="true"></div>
    </div>`;

  // The script's observer would run after Jest closes the window.
  jest.spyOn(MutationObserver.prototype, "observe").mockImplementation();
  window.eval(SCRIPT);
  document.dispatchEvent(new Event("DOMContentLoaded"));
  expect(railVisibility()).toBe("hidden");

  const style = document.createElement("style");
  style.textContent = CSS;
  document.head.appendChild(style);
  expect(root.getAttribute("data-onyx-fullscreen")).toBe("false");
  expect(railVisibility()).toBe("visible");

  window.eval("window.__onyxDesktop.sync(1, true)");
  expect(root.getAttribute("data-onyx-fullscreen")).toBe("true");
  expect(railVisibility()).toBe("visible");

  // React drops the attributes it did not set, and keeps <style> in <head>.
  root.removeAttribute("data-onyx-fullscreen");
  root.removeAttribute("style");
  expect(railVisibility()).toBe("visible");
});

// The New Tab page (/nrf) shows the sidebar without the root layout. Its page has
// its own title-bar inset, so the rail gets no empty row there.
it("the rail leaves room for the traffic lights only in the root layout", () => {
  const rail = `<div data-railed="true"><div class="opal-sidebar-rail"></div></div>`;
  document.head.innerHTML = `<style id="onyx-desktop-chrome"></style><style>${CSS}</style>`;
  document.body.innerHTML = `
    <div class="opal-root-layout">${rail}</div>
    <div>${rail}</div>`;

  const [inLayout, alone] = [
    ...document.querySelectorAll(".opal-sidebar-rail"),
  ].map((element) => getComputedStyle(element).paddingTop);
  expect(inLayout).toContain("30px");
  expect(alone).toBe("");
});
