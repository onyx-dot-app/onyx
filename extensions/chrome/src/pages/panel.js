import { storePreferences } from "../ui/lib/theme";
import {
  hideAuthModal,
  hideErrorModal,
  showErrorModal,
  showAuthModal,
} from "../ui/lib/modals.tsx";
import {
  CHROME_MESSAGE,
  SIDE_PANEL_PATH,
  BROWSER_MESSAGES,
  SIDE_PANEL_PORT,
  IFRAME_LOAD_TIMEOUT_MS,
} from "../utils/constants.js";
import { getInstallationId, getOnyxDomain } from "../utils/storage.js";
import { panelInputKey } from "../utils/panel.js";

(function () {
  // Opening the panel connects the chat browser socket now, not at the next retry.
  chrome.runtime.sendMessage({ action: BROWSER_MESSAGES.WAKE }).catch(() => {});

  const iframe = document.getElementById("onyx-panel-iframe");
  const loadingScreen = document.getElementById("loading-screen");

  const tabId = Number(new URLSearchParams(location.search).get("tabId"));
  const inputKey = panelInputKey(tabId);
  let readingTab = false;
  let iframeLoaded = false;
  let iframeLoadTimeout;
  let authRequired = false;

  // Returns the origin of the Onyx app loaded in the iframe.
  // We derive the origin from iframe.src so postMessage payloads
  // (including tab URLs) are only delivered to the expected page.
  // Throws if iframe.src is not a valid URL — this is intentional:
  // postMessage must never fall back to the unsafe wildcard "*".
  function getIframeOrigin() {
    return new URL(iframe.src).origin;
  }

  async function initializePanel() {
    let latest = 0;
    async function load(input) {
      const request = ++latest;
      if (input) void chrome.storage.session.remove(inputKey);
      // The configured server can change while this panel stays open.
      const domain = await getOnyxDomain();
      if (request !== latest) return;
      const prompt = input && Date.now() - input.timestamp < 5000
        ? "?user-prompt=" + encodeURIComponent(input.selectedText).replace(/\(/g, "%28").replace(/\)/g, "%29")
        : "";
      readingTab = false;
      authRequired = false;
      iframeLoaded = false;
      hideAuthModal();
      hideErrorModal();
      iframe.src = domain + SIDE_PANEL_PATH + prompt;
      clearTimeout(iframeLoadTimeout);
      startIframeLoadTimeout();
    }
    // A selection can arrive before the panel loads or while it is open.
    chrome.storage.onChanged.addListener((changes, area) => {
      if (area === "session" && changes[inputKey]?.newValue)
        void load(changes[inputKey].newValue);
    });
    const stored = await chrome.storage.session.get(inputKey);
    if (latest === 0) await load(stored[inputKey]);
  }

  function sendTabUrl(url) {
    if (!readingTab || !url) return;
    iframe.contentWindow?.postMessage(
      { type: CHROME_MESSAGE.TAB_URL_UPDATED, url },
      getIframeOrigin()
    );
  }

  chrome.tabs.onUpdated.addListener((id, change) => {
    if (id === tabId) sendTabUrl(change.url);
  });

  function startIframeLoadTimeout() {
    iframeLoadTimeout = setTimeout(() => {
      if (!iframeLoaded) {
        if (authRequired) {
          showAuthModal();
        } else {
          showErrorModal(iframe.src);
        }
      }
    }, IFRAME_LOAD_TIMEOUT_MS);
  }

  function handleMessage(event) {
    // Only trust messages from the Onyx app iframe.
    // Check both source identity and origin so that a cross-origin page
    // navigated to inside the iframe cannot send privileged extension
    // messages (e.g. TAB_READING_ENABLED) after iframe.src changes.
    // getIframeOrigin() throws if iframe.src is not yet a valid URL —
    // catching it here fails closed (message is rejected, not processed).
    if (event.source !== iframe.contentWindow) return;
    try {
      if (event.origin !== getIframeOrigin()) return;
    } catch {
      return;
    }
    if (event.data.type === CHROME_MESSAGE.ONYX_APP_LOADED) {
      clearTimeout(iframeLoadTimeout);
      iframeLoaded = true;
      showIframe();
      if (iframe.contentWindow) {
        iframe.contentWindow.postMessage(
          { type: "PANEL_READY" },
          getIframeOrigin()
        );
      }
      sendActiveTab();
    } else if (event.data.type === CHROME_MESSAGE.PREFERENCES_UPDATED) {
      storePreferences(event.data.payload);
    } else if (event.data.type === CHROME_MESSAGE.AUTH_REQUIRED) {
      authRequired = true;
    } else if (event.data.type === CHROME_MESSAGE.TAB_READING_ENABLED) {
      readingTab = true;
      void chrome.tabs.get(tabId).then((tab) => sendTabUrl(tab.url));
    } else if (event.data.type === CHROME_MESSAGE.TAB_READING_DISABLED) {
      readingTab = false;
    }
  }

  function showIframe() {
    iframe.style.opacity = "1";
    loadingScreen.style.opacity = "0";
    setTimeout(() => {
      loadingScreen.style.display = "none";
    }, 500);
  }

  async function sendBrowserContext() {
    if (!iframe.src) return;
    const tab = await chrome.tabs.get(tabId);
    iframe.contentWindow?.postMessage(
      {
        type: CHROME_MESSAGE.BROWSER_CONTEXT,
        installation_id: await getInstallationId(),
        window_id: tab.windowId,
        tab_id: tab.id,
      },
      getIframeOrigin()
    );
  }
  const sendActiveTab = () => void sendBrowserContext().catch(() => {});

  iframe.addEventListener("load", sendActiveTab);

  chrome.tabs.onAttached.addListener((id) => {
    if (id === tabId) sendActiveTab();
  });

  function connectPort() {
    const port = chrome.runtime.connect({ name: SIDE_PANEL_PORT });
    port.onDisconnect.addListener(connectPort);
  }
  connectPort();

  window.addEventListener("message", handleMessage);

  void initializePanel();
})();
