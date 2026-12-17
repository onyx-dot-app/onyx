import {
  CHROME_SPECIFIC_STORAGE_KEYS,
  ACTIONS,
  BROWSER_MESSAGES,
  SIDE_PANEL_PORT,
} from "./src/utils/constants.js";
import {
  getOnyxDomain,
  getUseOnyxAsDefaultNewTab,
  setUseOnyxAsDefaultNewTab,
  isNewTabOverrideChange,
} from "./src/utils/storage.js";
import * as browserRelay from "./src/browser/relay.js";
import { handleEvent as handleDebuggerEvent } from "./src/browser/driver.js";
import { openTabPanel, panelInputKey, panelPath } from "./src/utils/panel.js";

// Open welcome page on first install
chrome.runtime.onInstalled.addListener((details) => {
  if (details.reason === "install") {
    chrome.storage.local.get(
      { [CHROME_SPECIFIC_STORAGE_KEYS.ONBOARDING_COMPLETE]: false },
      (result) => {
        if (!result[CHROME_SPECIFIC_STORAGE_KEYS.ONBOARDING_COMPLETE]) {
          chrome.tabs.create({ url: "ui/pages/welcome.html" });
        }
      }
    );
  }
});

async function setupSidePanel() {
  if (chrome.sidePanel) {
    try {
      // Don't auto-open side panel on action click since we have a popup menu
      await chrome.sidePanel.setPanelBehavior({
        openPanelOnActionClick: false,
      });
    } catch (error) {
      console.error("Error setting up side panel:", error);
    }
  }
}

async function sendToOnyx(selectedText, tabId) {
  const key = panelInputKey(tabId);
  const stored = chrome.storage.session.set({
    [key]: { selectedText, timestamp: Date.now() },
  });
  try {
    await Promise.all([stored, openTabPanel(tabId)]);
  } catch (error) {
    await chrome.storage.session.remove(key);
    throw error;
  }
}

async function toggleNewTabOverride() {
  try {
    const newValue = !(await getUseOnyxAsDefaultNewTab());
    const updated = await setUseOnyxAsDefaultNewTab(newValue);
    if (!updated) {
      console.warn("New tab override is managed by policy; ignoring toggle");
      return;
    }

    chrome.notifications.create({
      type: "basic",
      iconUrl: "icon.png",
      title: "Onyx New Tab",
      message: `New Tab Override ${newValue ? "enabled" : "disabled"}`,
    });

    chrome.tabs.query({}, (tabs) => {
      tabs.forEach((tab) => {
        chrome.tabs.sendMessage(tab.id, {
          action: "newTabOverrideToggled",
          value: newValue,
        });
      });
    });
  } catch (error) {
    console.error("Error toggling new tab override:", error);
  }
}

// Note: This listener won't fire when a popup is defined in manifest.json
// The popup will show instead. This is kept as a fallback if popup is removed.
chrome.action.onClicked.addListener((tab) => {
  void openTabPanel(tab.id);
});

// Panel ports reconnect after a worker restart, even without browser control.
const browserControlAvailable = !!(chrome.debugger && chrome.tabGroups && chrome.alarms);
const sidePanelPorts = new Map();
function hasPanel(tabId) {
  return [...sidePanelPorts.values()].includes(tabId);
}
browserRelay.setSidePanelCheck(hasPanel);
chrome.runtime.onConnect.addListener((port) => {
  if (port.name !== SIDE_PANEL_PORT) return;
  const url = new URL(port.sender?.url ?? "about:blank");
  const tabId = Number(url.searchParams.get("tabId"));
  if (!Number.isInteger(tabId) || tabId <= 0 ||
      url.href !== chrome.runtime.getURL(panelPath(tabId))) return;
  const opened = !hasPanel(tabId);
  sidePanelPorts.set(port, tabId);
  if (opened && browserControlAvailable) void browserRelay.onSidePanelOpened(tabId);
  port.onDisconnect.addListener(() => {
    sidePanelPorts.delete(port);
    if (!hasPanel(tabId) && browserControlAvailable)
      void browserRelay.onSidePanelClosed(tabId);
  });
});

chrome.commands.onCommand.addListener(async (command, commandTab) => {
  if (command === ACTIONS.TOGGLE_NEW_TAB_OVERRIDE) {
    toggleNewTabOverride();
  } else if (command === ACTIONS.OPEN_SIDE_PANEL) {
    const tabId = commandTab?.id;
    if (tabId === undefined) return;
    if (hasPanel(tabId)) {
      await chrome.sidePanel.setOptions({ tabId, enabled: false });
    } else {
      await openTabPanel(tabId);
    }
  }
});

chrome.runtime.onMessage.addListener((request, sender, sendResponse) => {
  if (Object.values(BROWSER_MESSAGES).includes(request.action)) {
    // Only the extension's own pages may send these, not content scripts.
    if (!(sender.url ?? "").startsWith(chrome.runtime.getURL(""))) return false;
    return browserRelay.handleRuntimeMessage(request, sendResponse);
  }
  if (request.action === ACTIONS.GET_CURRENT_ONYX_DOMAIN) {
    getOnyxDomain().then((domain) => {
      sendResponse({ [CHROME_SPECIFIC_STORAGE_KEYS.ONYX_DOMAIN]: domain });
    });
    return true;
  }
  if (request.action === ACTIONS.OPEN_SIDE_PANEL_WITH_INPUT && sender.tab?.id !== undefined) {
    sendToOnyx(request.selectedText, sender.tab.id).then(
      () => sendResponse({ ok: true }),
      (error) => {
        console.error("Error opening side panel with text:", error);
        sendResponse({ ok: false });
      }
    );
    return true;
  }
});

chrome.storage.onChanged.addListener((changes, namespace) => {
  if (isNewTabOverrideChange(changes, namespace)) {
    const newValue =
      changes[CHROME_SPECIFIC_STORAGE_KEYS.USE_ONYX_AS_DEFAULT_NEW_TAB]
        .newValue;

    if (namespace === "local" && newValue === false) {
      chrome.runtime.openOptionsPage();
    }
  }
});

chrome.omnibox.setDefaultSuggestion({
  description: 'Search Onyx for "%s"',
});

chrome.omnibox.onInputEntered.addListener(async (text) => {
  try {
    const domain = await getOnyxDomain();
    const searchUrl = `${domain}/chat?user-prompt=${encodeURIComponent(text)}`;

    chrome.tabs.update({ url: searchUrl });
  } catch (error) {
    console.error("Error handling omnibox search:", error);
  }
});

chrome.omnibox.onInputChanged.addListener((text, suggest) => {
  if (text.trim()) {
    suggest([
      {
        content: text,
        description: `Search Onyx for "<match>${text}</match>"`,
      },
    ]);
  }
});

setupSidePanel();

// Chat browser control: one socket to Onyx, kept up by pings and an alarm.
function startBrowserControl() {
  chrome.debugger.onEvent.addListener(handleDebuggerEvent);
  chrome.debugger.onDetach.addListener(browserRelay.onDebuggerDetach);
  chrome.tabs.onRemoved.addListener(browserRelay.onTabRemoved);
  chrome.tabs.onAttached.addListener(browserRelay.onTabAttached);
  chrome.tabs.onUpdated.addListener(browserRelay.onTabUpdated);
  chrome.alarms.create(browserRelay.CONNECT_ALARM, { periodInMinutes: 1 });
  chrome.alarms.onAlarm.addListener((alarm) => {
    if (alarm.name !== browserRelay.CONNECT_ALARM) return;
    void browserRelay.checkExpiry();
    void browserRelay.connect();
  });
  chrome.storage.onChanged.addListener((changes, namespace) => {
    if (
      (namespace === "local" || namespace === "managed") &&
      (CHROME_SPECIFIC_STORAGE_KEYS.ONYX_DOMAIN in changes ||
        CHROME_SPECIFIC_STORAGE_KEYS.BROWSER_CONTROL_DISABLED in changes)
    ) {
      void browserRelay.endGrant(true).then(() => browserRelay.reconnect());
    }
  });
  void browserRelay.connect();
}

// After an update, Chrome withholds the new permissions until the user
// approves them. The rest of the extension runs without browser control.
if (browserControlAvailable) startBrowserControl();
else void browserRelay.markUnavailable();
