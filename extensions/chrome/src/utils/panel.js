export function panelPath(tabId) {
  return `ui/pages/panel.html?tabId=${tabId}`;
}

export function panelInputKey(tabId) {
  return `pendingInput:${tabId}`;
}

export async function openTabPanel(tabId) {
  // Issue both calls in the click handler. Awaiting either loses Chrome’s user gesture.
  const configured = chrome.sidePanel.setOptions({
    tabId,
    path: panelPath(tabId),
    enabled: true,
  });
  await Promise.all([configured, chrome.sidePanel.open({ tabId })]);
}
