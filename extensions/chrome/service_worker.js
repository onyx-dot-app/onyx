import {
  CHROME_SPECIFIC_STORAGE_KEYS,
  ACTIONS,
  BROWSER_MESSAGES,
  SIDE_PANEL_PATH,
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

const sidePanelOpenState = new Map();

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

async function openSidePanel(tabId) {
  try {
    await chrome.sidePanel.open({ tabId });
  } catch (error) {
    console.error("Error opening side panel:", error);
  }
}

function encodeUserPrompt(text) {
  return encodeURIComponent(text).replace(/\(/g, "%28").replace(/\)/g, "%29");
}

async function sendToOnyx(info, tab) {
  const selectedText = encodeUserPrompt(info.selectionText);
  const currentUrl = encodeURIComponent(tab.url);

  try {
    const domain = await getOnyxDomain();
    const url = `${domain}${SIDE_PANEL_PATH}?user-prompt=${selectedText}`;

    await openSidePanel(tab.id);
    chrome.runtime.sendMessage({
      action: ACTIONS.OPEN_SIDE_PANEL_WITH_INPUT,
      url: url,
      pageUrl: tab.url,
    });
  } catch (error) {
    console.error("Error sending to Onyx:", error);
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
  openSidePanel(tab.id);
});

chrome.commands.onCommand.addListener(async (command) => {
  if (command === ACTIONS.SEND_TO_ONYX) {
    try {
      const [tab] = await chrome.tabs.query({
        active: true,
        lastFocusedWindow: true,
      });
      if (tab) {
        const response = await chrome.tabs.sendMessage(tab.id, {
          action: ACTIONS.GET_SELECTED_TEXT,
        });
        const selectedText = response?.selectedText || "";
        sendToOnyx({ selectionText: selectedText }, tab);
      }
    } catch (error) {
      console.error("Error sending to Onyx:", error);
    }
  } else if (command === ACTIONS.TOGGLE_NEW_TAB_OVERRIDE) {
    toggleNewTabOverride();
  } else if (command === ACTIONS.CLOSE_SIDE_PANEL) {
    try {
      await chrome.sidePanel.hide();
    } catch (error) {
      console.error("Error closing side panel via command:", error);
    }
  } else if (command === ACTIONS.OPEN_SIDE_PANEL) {
    chrome.tabs.query({ active: true, lastFocusedWindow: true }, (tabs) => {
      if (tabs && tabs.length > 0) {
        const tab = tabs[0];
        const windowId = tab.windowId;
        const isOpen = sidePanelOpenState.get(windowId) || false;

        if (isOpen) {
          chrome.sidePanel.setOptions({ enabled: false }, () => {
            chrome.sidePanel.setOptions({ enabled: true });
            sidePanelOpenState.set(windowId, false);
          });
        } else {
          chrome.sidePanel.open({ tabId: tab.id });
          sidePanelOpenState.set(windowId, true);
        }
      }
    });
    return;
  } else {
    console.log("Unhandled command:", command);
  }
});

async function sendActiveTabUrlToPanel() {
  try {
    const [tab] = await chrome.tabs.query({
      active: true,
      lastFocusedWindow: true,
    });
    if (tab?.url) {
      chrome.runtime.sendMessage({
        action: ACTIONS.TAB_URL_UPDATED,
        url: tab.url,
      });
    }
  } catch (error) {
    console.error("[Onyx SW] Error sending tab URL:", error);
  }
}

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
  if (request.action === ACTIONS.CLOSE_SIDE_PANEL) {
    closeSidePanel();
    getOnyxDomain().then((domain) => {
      chrome.tabs.create({ url: `${domain}/auth/login`, active: true });
    });
    return true;
  }
  if (request.action === ACTIONS.OPEN_SIDE_PANEL_WITH_INPUT) {
    const { selectedText, pageUrl } = request;
    const tabId = sender.tab?.id;
    const windowId = sender.tab?.windowId;

    if (tabId && windowId) {
      getOnyxDomain().then((onyxDomain) => {
        const encodedText = encodeUserPrompt(selectedText);
        const url = `${onyxDomain}${SIDE_PANEL_PATH}?user-prompt=${encodedText}`;

        chrome.storage.session.set({
          pendingInput: {
            url: url,
            pageUrl: pageUrl,
            timestamp: Date.now(),
          },
        });

        chrome.sidePanel
          .open({ windowId })
          .then(() => {
            chrome.runtime.sendMessage({
              action: ACTIONS.OPEN_ONYX_WITH_INPUT,
              url: url,
              pageUrl: pageUrl,
            });
          })
          .catch((error) => {
            console.error(
              "[Onyx SW] Error opening side panel with text:",
              error
            );
          });
      });
    } else {
      console.error("[Onyx SW] Missing tabId or windowId");
    }
    return true;
  }
  if (request.action === ACTIONS.TAB_READING_ENABLED) {
    chrome.storage.session.set({ tabReadingEnabled: true });
    sendActiveTabUrlToPanel();
    return false;
  }
  if (request.action === ACTIONS.TAB_READING_DISABLED) {
    chrome.storage.session.set({ tabReadingEnabled: false });
    return false;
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

chrome.windows.onRemoved.addListener((windowId) => {
  sidePanelOpenState.delete(windowId);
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

chrome.tabs.onActivated.addListener(async (activeInfo) => {
  const result = await chrome.storage.session.get({ tabReadingEnabled: false });
  if (!result.tabReadingEnabled) return;
  try {
    const tab = await chrome.tabs.get(activeInfo.tabId);
    if (tab.url) {
      chrome.runtime.sendMessage({
        action: ACTIONS.TAB_URL_UPDATED,
        url: tab.url,
      });
    }
  } catch (error) {
    console.error("[Onyx SW] Error on tab activated:", error);
  }
});

chrome.tabs.onUpdated.addListener(async (tabId, changeInfo, tab) => {
  if (!changeInfo.url) return;
  const result = await chrome.storage.session.get({ tabReadingEnabled: false });
  if (!result.tabReadingEnabled) return;
  try {
    const [activeTab] = await chrome.tabs.query({
      active: true,
      lastFocusedWindow: true,
    });
    if (activeTab?.id === tabId) {
      chrome.runtime.sendMessage({
        action: ACTIONS.TAB_URL_UPDATED,
        url: changeInfo.url,
      });
    }
  } catch (error) {
    console.error("[Onyx SW] Error on tab updated:", error);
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
  // A side panel holds a port with its window ID. When its last port closes,
  // the panel is gone and its chat loses access.
  const sidePanelPorts = new Map();
  browserRelay.setSidePanelCheck((windowId) =>
    [...sidePanelPorts.values()].includes(windowId)
  );
  chrome.runtime.onConnect.addListener((port) => {
    if (port.name !== SIDE_PANEL_PORT) return;
    port.onMessage.addListener((message) => {
      if (typeof message?.window_id !== "number") return;
      const opened = ![...sidePanelPorts.values()].includes(message.window_id);
      sidePanelPorts.set(port, message.window_id);
      // The panel's first port: its tab joins an Onyx group
      if (opened) void browserRelay.onSidePanelOpened(message.window_id);
    });
    port.onDisconnect.addListener(() => {
      const windowId = sidePanelPorts.get(port);
      sidePanelPorts.delete(port);
      if (
        windowId !== undefined &&
        ![...sidePanelPorts.values()].includes(windowId)
      )
        void browserRelay.onSidePanelClosed(windowId);
    });
  });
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
if (chrome.debugger && chrome.tabGroups && chrome.alarms)
  startBrowserControl();
else void browserRelay.markUnavailable();
