import {
  getUseOnyxAsDefaultNewTab,
  setUseOnyxAsDefaultNewTab,
  isNewTabOverrideManaged,
} from "../utils/storage.js";
import { BROWSER_MESSAGES } from "../utils/constants.js";

document.addEventListener("DOMContentLoaded", async function () {
  const defaultNewTabToggle = document.getElementById("defaultNewTabToggle");
  const openSidePanelButton = document.getElementById("openSidePanel");
  const openOptionsButton = document.getElementById("openOptions");
  const newTabManagedNotice = document.getElementById("newTabManagedNotice");

  async function loadSetting() {
    const [value, managed] = await Promise.all([
      getUseOnyxAsDefaultNewTab(),
      isNewTabOverrideManaged(),
    ]);
    if (defaultNewTabToggle) {
      defaultNewTabToggle.checked = !!value;
      defaultNewTabToggle.disabled = managed;
    }
    if (newTabManagedNotice) {
      newTabManagedNotice.style.display = managed ? "block" : "none";
    }
  }

  async function toggleSetting() {
    const updated = await setUseOnyxAsDefaultNewTab(
      defaultNewTabToggle.checked
    );
    if (!updated) await loadSetting();
  }

  async function openSidePanel() {
    try {
      const [tab] = await chrome.tabs.query({
        active: true,
        currentWindow: true,
      });
      if (tab && chrome.sidePanel) {
        await chrome.sidePanel.open({ tabId: tab.id });
        window.close();
      }
    } catch (error) {
      console.error("Error opening side panel:", error);
    }
  }

  function openOptions() {
    chrome.runtime.openOptionsPage();
    window.close();
  }

  const STATE_LABELS = {
    connected: "Connected",
    offline: "Offline",
    signed_out: "Sign in to Onyx",
    disabled: "Turned off",
  };

  // The row follows the grant while the popup is open: the worker can end it,
  // or its end can pass.
  let grantExpiry = 0;
  // Only the newest read shows: an older reply can carry a grant that ended
  let latestRead = 0;
  chrome.storage.onChanged.addListener((changes, area) => {
    if (
      area === "session" &&
      ("onyxBrowserGrant" in changes || "onyxBrowserStatus" in changes)
    )
      void loadBrowserControl();
  });

  async function loadBrowserControl() {
    const read = ++latestRead;
    const answer = await chrome.runtime.sendMessage({
      action: BROWSER_MESSAGES.STATE,
    });
    if (read !== latestRead) return;
    const status = answer?.value?.status ?? { state: "offline" };
    // A grant past its end shows as none; the next check ends it.
    const stored = answer?.value?.grant;
    const grant =
      stored && stored.expires_at * 1000 > Date.now() ? stored : null;
    // A server without chat browser control shows no row for it, unless a
    // grant still needs its Stop button.
    document.getElementById("browserControl").style.display =
      status.state === "unsupported" && !grant ? "none" : "";
    document.getElementById("browserState").textContent =
      STATE_LABELS[status.state] ?? "Offline";
    const grantRow = document.getElementById("browserGrant");
    grantRow.hidden = !grant;
    clearTimeout(grantExpiry);
    if (grant)
      grantExpiry = setTimeout(
        () => void loadBrowserControl(),
        grant.expires_at * 1000 - Date.now() + 100
      );
    if (grant) {
      const count = grant.tabs.length;
      const chat = `"${grant.chat_title || "a chat"}"`;
      document.getElementById("browserGrantText").textContent =
        status.state !== "connected"
          ? `Onyx can use this Chrome for ${chat} when it connects again.`
          : count === 0
            ? `Onyx can use this Chrome for ${chat}.`
            : `Onyx is using ${count} tab${count === 1 ? "" : "s"} for ${chat}.`;
    }
  }

  document.getElementById("browserStop").addEventListener("click", async () => {
    await chrome.runtime.sendMessage({ action: BROWSER_MESSAGES.STOP });
    await loadBrowserControl();
  });

  await loadSetting();
  await loadBrowserControl();

  if (defaultNewTabToggle) {
    defaultNewTabToggle.addEventListener("change", toggleSetting);
  }

  if (openSidePanelButton) {
    openSidePanelButton.addEventListener("click", openSidePanel);
  }

  if (openOptionsButton) {
    openOptionsButton.addEventListener("click", openOptions);
  }
});
