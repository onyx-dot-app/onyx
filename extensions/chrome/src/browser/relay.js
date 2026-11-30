// The extension's link to Onyx for chat browser control. It keeps one
// websocket to the Onyx deployment, answers the commands of the chat that
// Onyx bound to this Chrome, and keeps that grant. The backend half is
// backend/onyx/browser_extension/relay.py.

import { BROWSER_MESSAGES, CHROME_SPECIFIC_STORAGE_KEYS } from "../utils/constants.js";
import { getOnyxDomain, getManagedSettings, getInstallationId } from "../utils/storage.js";
import * as driver from "./driver.js";

const GRANT_KEY = "onyxBrowserGrant";
const STATUS_KEY = "onyxBrowserStatus";
// Stops that Onyx has not heard yet: sent on the next welcome.
const PENDING_ENDS_KEY = "onyxBrowserPendingEnds";
export const CONNECT_ALARM = "onyxBrowserConnect";
const PING_MS = 20_000;
const MAX_BACKOFF_MS = 60_000;
const GROUP_TITLE = "Onyx";

let socket = null;
let connecting = false;
let failures = 0;
let retryTimer = null;
let commands = Promise.resolve();
// Each reconnect starts a new generation; an older connect attempt stops.
let generation = 0;
// Changes of the grant run one at a time, so a late write never brings back
// a grant that Stop removed.
let grantChanges = Promise.resolve();

function serial(change) {
  const run = grantChanges.then(change);
  grantChanges = run.catch(() => {});
  return run;
}

// ---- state in chrome.storage.session ----

async function readSession(key, fallback) {
  const stored = await chrome.storage.session.get(key);
  return stored[key] ?? fallback;
}

const getGrant = () => readSession(GRANT_KEY, null);
const setGrant = (grant) => chrome.storage.session.set({ [GRANT_KEY]: grant });

async function setStatus(status) {
  await chrome.storage.session.set({ [STATUS_KEY]: status });
}

async function controlDisabled() {
  const managed = await getManagedSettings();
  return managed[CHROME_SPECIFIC_STORAGE_KEYS.BROWSER_CONTROL_DISABLED] === true;
}

// ---- socket ----

function sendMessage(message) {
  if (socket?.readyState === WebSocket.OPEN) {
    socket.send(JSON.stringify(message));
    return true;
  }
  return false;
}

// The 1-minute alarm also calls connect(), so the backoff stays short.
function scheduleRetry() {
  failures += 1;
  clearTimeout(retryTimer);
  retryTimer = setTimeout(connect, Math.min(1000 * 2 ** failures, MAX_BACKOFF_MS));
}

/** The status for a refused token request. A 403 is also the admin switch. */
async function refusedState(response) {
  if (response.status === 403) {
    const body = await response.json().catch(() => null);
    if (body?.error_code === "FEATURE_DISABLED") return "disabled";
  }
  return response.status === 401 || response.status === 403 ? "signed_out" : "offline";
}

export async function connect() {
  if (socket || connecting) return;
  connecting = true;
  const attempt = generation;
  // A reconnect started a newer attempt: this one changes nothing more.
  const stale = () => attempt !== generation;
  try {
    if (await controlDisabled()) {
      if (!stale()) await setStatus({ state: "disabled" });
      return;
    }
    if (stale()) return;
    const domain = await getOnyxDomain();
    const response = await fetch(`${domain}/api/chat/browser/extension/token`, {
      method: "POST",
      credentials: "include",
    });
    if (stale()) return;
    if (!response.ok) {
      await setStatus({ state: await refusedState(response) });
      scheduleRetry();
      return;
    }
    const { token } = await response.json();
    // A reconnect or a policy change while the token was on its way wins.
    if (stale() || (await controlDisabled()) || stale()) return;
    const url = `${domain.replace(/^http/, "ws")}/api/chat/browser/extension/ws?token=${encodeURIComponent(token)}`;
    const ws = new WebSocket(url);
    socket = ws;
    let wsPing = null;
    ws.onopen = async () => {
      ws.send(
        JSON.stringify({
          type: "hello",
          installation_id: await getInstallationId(),
          label: `Chrome on ${navigator.userAgentData?.platform || navigator.platform}`,
          version: chrome.runtime.getManifest().version,
        })
      );
      wsPing = setInterval(() => {
        if (ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: "ping" }));
      }, PING_MS);
    };
    ws.onmessage = (event) => {
      let message;
      try {
        message = JSON.parse(event.data);
      } catch {
        return;
      }
      void handleMessage(message).catch((error) => console.error("[Onyx browser]", error));
    };
    ws.onclose = (event) => {
      clearInterval(wsPing);
      // An old socket's close leaves its replacement alone.
      if (socket !== ws) return;
      socket = null;
      // The admin switch or the account refused: Chrome leaves the chat's tabs.
      if (event.code === 4403) void endGrant(false);
      void setStatus({ state: event.code === 4403 ? "disabled" : "offline" });
      scheduleRetry();
    };
  } catch (error) {
    if (stale()) return;
    socket = null;
    await setStatus({ state: "offline" });
    scheduleRetry();
  } finally {
    if (!stale()) connecting = false;
  }
}

const WAKE_MS = 5_000;
let lastWake = 0;

/** Connect now when the user is looking, for example after an admin turns
 * the feature back on, instead of at the end of the backoff. */
export function wake() {
  if (socket || connecting || Date.now() - lastWake < WAKE_MS) return;
  lastWake = Date.now();
  failures = 0;
  clearTimeout(retryTimer);
  void connect();
}

export async function reconnect() {
  generation += 1;
  socket?.close();
  socket = null;
  connecting = false;
  failures = 0;
  await connect();
}

async function handleMessage(message) {
  switch (message.type) {
    case "welcome":
      failures = 0;
      await setStatus({ state: "connected" });
      await sendPendingEnds();
      await reportGrant();
      break;
    case "command":
      commands = commands.then(() => runCommand(message));
      break;
    case "bind":
      await serial(() => bind(message));
      await reportGrant();
      break;
    case "screencast": {
      const grant = await getGrant();
      if (grant && grant.chat_session_id === message.chat_session_id) {
        preview = { chatSessionId: grant.chat_session_id, origins: message.origins ?? [] };
        screencastUntil = Date.now() + SCREENCAST_MS;
        clearTimeout(screencastTimer);
        screencastTimer = setTimeout(refreshStream, SCREENCAST_MS + 50);
        await refreshStream();
      }
      break;
    }
    case "end_grant": {
      const grant = await getGrant();
      if (grant && grant.chat_session_id === message.chat_session_id) await endGrant(false);
      break;
    }
    default:
      break;
  }
}

// ---- live preview ----

// A viewer keeps the stream alive: frames flow for this long after its last
// screencast message, at most one per FRAME_GAP_MS.
const SCREENCAST_MS = 15_000;
const FRAME_GAP_MS = 250;
let screencastUntil = 0;
let screencastTimer = null;
let streamingTab = null;
let lastFrameAt = 0;
let streamChanges = Promise.resolve();
// The chat and sites of the server's last screencast message. An "Approve
// once" site leaves the list when its response ends, though it stays in the
// grant's command origins.
let preview = { chatSessionId: null, origins: [] };

/** The grant as the preview sees it: the sites that the server allows for
 * the preview of this chat, none for another chat. */
async function previewGrant() {
  const grant = await getGrant();
  if (!grant) return null;
  const origins = preview.chatSessionId === grant.chat_session_id ? preview.origins : [];
  return { ...grant, origins };
}

/** End the preview of an ended or replaced grant. */
function forgetPreview() {
  preview = { chatSessionId: null, origins: [] };
  lastChange = null;
  screencastUntil = 0;
  void refreshStream();
}

/** Stream the grant's current tab while a viewer watches; stop otherwise or
 * when the current tab changes. */
function refreshStream() {
  const run = streamChanges.then(async () => {
    const wantedFor = async () => {
      const grant = await previewGrant();
      if (!grant || Date.now() >= screencastUntil || grant.current == null) return null;
      // Attaching shows Chrome's debugging bar, so a tab on a site that the
      // user has not allowed yet is not streamed. Chrome does not paint a
      // background tab, so it is not streamed either.
      const tab = await chrome.tabs.get(grant.current).catch(() => null);
      return tab?.active && driver.isShared(grant, tab.url ?? "") ? grant.current : null;
    };
    const wanted = await wantedFor();
    if (wanted === streamingTab) return;
    if (streamingTab !== null) await driver.stopScreencast(streamingTab);
    streamingTab = null;
    // A Stop can end the grant while the old stream stops.
    if (wanted === null || (await wantedFor()) !== wanted) return;
    try {
      // A new stream's first frame is a change, even on an unchanged page.
      lastChange = null;
      await driver.startScreencast(wanted);
      streamingTab = wanted;
    } catch (error) {
      console.warn("[Onyx browser] Could not start the preview", error);
      return;
    }
    // Ended while it started: leave no attachment behind.
    if ((await wantedFor()) !== wanted) {
      await driver.stopScreencast(wanted);
      streamingTab = null;
      if (!(await getGrant())?.tabs.includes(wanted)) await driver.detach(wanted);
    }
  });
  streamChanges = run.catch(() => {});
  return run;
}

// CSS px added around a covered frame
const COVER_MARGIN = 4;

/** The picture's JPEG with each frame from another site painted over. */
async function coverFrames(data, width, boxes) {
  if (boxes.length === 0) return data;
  const bytes = Uint8Array.from(atob(data), (c) => c.charCodeAt(0));
  const bitmap = await createImageBitmap(new Blob([bytes], { type: "image/jpeg" }));
  const canvas = new OffscreenCanvas(bitmap.width, bitmap.height);
  const context = canvas.getContext("2d");
  context.drawImage(bitmap, 0, 0);
  const scale = bitmap.width / width;
  context.fillStyle = "#d4d4d4";
  for (const box of boxes)
    context.fillRect(
      (box.x - COVER_MARGIN) * scale,
      (box.y - COVER_MARGIN) * scale,
      (box.width + 2 * COVER_MARGIN) * scale,
      (box.height + 2 * COVER_MARGIN) * scale
    );
  const blob = await canvas.convertToBlob({ type: "image/jpeg", quality: 0.6 });
  const out = new Uint8Array(await blob.arrayBuffer());
  let binary = "";
  for (let i = 0; i < out.length; i += 0x8000)
    binary += String.fromCharCode(...out.subarray(i, i + 0x8000));
  return btoa(binary);
}

// The screencast only tells that the page changed; each change takes one
// picture, at most one per FRAME_GAP_MS, the last one after the gap.
let changedTab = null;
let capturing = false;
// The last screencast frame. A picture makes Chrome send the same frame
// again, which is no change.
let lastChange = null;

driver.onFrame((tabId, { data }) => {
  if (Date.now() >= screencastUntil) {
    void refreshStream();
    return;
  }
  const change = `${tabId}:${data}`;
  if (change === lastChange) return;
  lastChange = change;
  changedTab = tabId;
  if (!capturing) void captureChanges();
});

async function captureChanges() {
  capturing = true;
  try {
    while (changedTab !== null && Date.now() < screencastUntil) {
      const wait = lastFrameAt + FRAME_GAP_MS - Date.now();
      if (wait > 0) await new Promise((resolve) => setTimeout(resolve, wait));
      const tabId = changedTab;
      changedTab = null;
      lastFrameAt = Date.now();
      await sendPicture(tabId).catch((error) =>
        console.warn("[Onyx browser] Could not take the preview picture", error)
      );
    }
  } finally {
    capturing = false;
  }
}

async function sendPicture(tabId) {
  const grant = await previewGrant();
  if (!grant || grant.current !== tabId) return;
  const tab = await chrome.tabs.get(tabId).catch(() => null);
  if (!tab || !driver.isShared(grant, tab.url ?? "")) return;
  // Frames from other sites are covered before the picture leaves Chrome.
  const picture = await driver.capturePreview(grant, tabId);
  if (!picture) return;
  const data = await coverFrames(picture.data, picture.width, picture.boxes);
  // A Stop or a change of sites while the picture was taken drops it.
  const latest = await previewGrant();
  if (
    !latest ||
    latest.id !== grant.id ||
    latest.current !== tabId ||
    latest.origins.join(",") !== grant.origins.join(",") ||
    Date.now() >= screencastUntil
  )
    return;
  sendMessage({
    type: "frame",
    chat_session_id: grant.chat_session_id,
    tab_id: String(tabId),
    width: Math.round(picture.width),
    height: Math.round(picture.height),
    data,
  });
}

driver.onPointer(async (tabId, phase, x, y) => {
  const grant = await getGrant();
  if (grant?.current !== tabId) return;
  sendMessage({
    type: "pointer",
    chat_session_id: grant.chat_session_id,
    tab_id: String(tabId),
    phase,
    x,
    y,
  });
});

// ---- commands ----

async function runCommand(message) {
  let reply;
  try {
    if (message.deadline * 1000 <= Date.now())
      throw new driver.OperationError("timeout", "The call expired before Chrome could start it.");
    // Every command carries the sites that the chat may use now.
    const grant = await serial(async () => {
      const stored = await getGrant();
      if (!stored || stored.chat_session_id !== message.chat_session_id) return null;
      const updated = { ...stored, origins: message.origins ?? [] };
      await setGrant(updated);
      // A site allowed just now shows its tabs' titles and URLs.
      const before = new Set(stored.origins ?? []);
      if (updated.origins.length !== before.size || updated.origins.some((o) => !before.has(o)))
        await sendGrant();
      return updated;
    });
    if (!grant)
      throw new driver.OperationError(
        "no_grant",
        "The user's Chrome is no longer connected to this chat."
      );
    if (grant.expires_at * 1000 <= Date.now()) {
      await endGrant(true);
      throw new driver.OperationError("no_grant", "The user's access to Chrome for this chat ended.");
    }
    // The server stops waiting at the deadline; a call never holds the queue past it.
    let timer;
    const expired = new Promise((_, reject) => {
      timer = setTimeout(
        () => reject(new driver.OperationError("timeout", "Chrome did not finish in time. Check the page before you retry.")),
        Math.max(0, message.deadline * 1000 - Date.now())
      );
    });
    // Tabs attach on demand; the driver attaches the rest that it touches.
    const target = Number(message.params?.tab ?? grant.current);
    if (grant.tabs.includes(target)) {
      const tab = await chrome.tabs.get(target).catch(() => null);
      if (tab && driver.isShared(grant, tab.url ?? "")) await driver.attach(target);
    }
    // The hooks act only on the grant that the command started with.
    const work = driver.call(
      grant,
      message.method,
      message.params ?? {},
      {
        addTab: (tabId) => addTab(tabId, grant.id),
        newTabOptions: () => newTabOptions(grant),
        setCurrent: (tabId) => setCurrent(tabId, grant.id),
      },
      message.deadline * 1000
    );
    work.catch(() => {});
    const result = await Promise.race([work, expired]).finally(() => clearTimeout(timer));
    reply = { ok: true, result };
  } catch (error) {
    reply = {
      ok: false,
      error: {
        code: error.code ?? "failed",
        message: String(error.message ?? error).slice(0, 2000),
      },
    };
  }
  sendMessage({ type: "result", command_id: message.command_id, ...reply });
}

// ---- grants ----

// The relay's limits on a tab's title and URL.
const MAX_TITLE_CHARS = 500;
const MAX_URL_CHARS = 2048;

/** The chat's tabs as Onyx shows them. A tab on a site that the chat may not
 * use goes without its title and URL. */
async function tabsFor(grant) {
  const tabs = [];
  for (const id of grant.tabs) {
    const tab = await chrome.tabs.get(id).catch(() => null);
    if (!tab) continue;
    const origin = driver.originOf(tab.url ?? "");
    const shared = origin !== null && grant.origins.includes(origin);
    tabs.push({
      id: String(tab.id),
      origin: origin ?? "",
      title: shared ? (tab.title ?? "").slice(0, MAX_TITLE_CHARS) : "",
      url: shared ? (tab.url ?? "").slice(0, MAX_URL_CHARS) : "",
      controller: driver.isHumanControlled(tab.id) ? "human" : "agent",
      background: !tab.active,
    });
  }
  return tabs;
}

/** Report the grant to Onyx, in turn with the other grant changes, so a
 * report never overtakes a Stop. */
function reportGrant() {
  return serial(sendGrant);
}

async function sendGrant() {
  const grant = await getGrant();
  if (!grant) return;
  sendMessage({
    type: "grant",
    grant: {
      chat_session_id: grant.chat_session_id,
      tabs: await tabsFor(grant),
      current: grant.current == null ? null : String(grant.current),
    },
  });
}

/** Put the tabs that are in no group into the chat's Onyx group. Tabs in
 * the user's own groups stay there. Returns the Onyx group's ID. */
async function groupTabs(tabIds, groupId) {
  try {
    const loose = [];
    let windowId = null;
    for (const id of tabIds) {
      const tab = await chrome.tabs.get(id).catch(() => null);
      if (tab && tab.groupId === chrome.tabGroups.TAB_GROUP_ID_NONE) {
        loose.push(id);
        windowId ??= tab.windowId;
      }
    }
    if (loose.length === 0) return groupId;
    if (groupId != null) {
      const group = await chrome.tabGroups.get(groupId).catch(() => null);
      if (group) return await chrome.tabs.group({ tabIds: loose, groupId });
    }
    // Without a window, Chrome makes the group in the focused window, which
    // can be a popup that takes no groups.
    const created = await chrome.tabs.group({ tabIds: loose, createProperties: { windowId } });
    await chrome.tabGroups.update(created, { title: GROUP_TITLE, color: "purple" });
    return created;
  } catch (error) {
    console.warn("[Onyx browser] Could not group tabs", error);
    return groupId;
  }
}

/** Bind a chat to this Chrome. Another chat's grant ends first. The agent
 * attaches to a tab only when it first needs it. */
async function bind(message) {
  let grant = await getGrant();
  if (grant && grant.chat_session_id !== message.chat_session_id) {
    await endGrantNow(false);
    grant = null;
  }
  grant = {
    id: crypto.randomUUID(),
    tabs: [],
    current: null,
    origins: [],
    group_id: null,
    ...grant,
    chat_session_id: message.chat_session_id,
    chat_title: message.chat_title,
    expires_at: message.expires_at,
    window_id: message.window_id ?? null,
    side_panel: message.side_panel === true,
  };
  const tabId = message.tab_id;
  const tab = tabId == null ? null : await chrome.tabs.get(tabId).catch(() => null);
  // Only a page with a web site joins: a blank or browser page may hold
  // another site's content, and has no site that Onyx can ask about.
  if (tab && driver.originOf(tab.url ?? "")) {
    grant.tabs = [...new Set([...grant.tabs, tabId])];
    grant.current = tabId;
    await setGrant(grant);
    grant.group_id = await groupTabs([tabId], grant.group_id);
  }
  await setGrant(grant);
  void refreshStream();
}

/** Where the agent's new tabs open: the bound window, else the user's
 * focused one. A side panel chat shows the tab; a web chat opens it behind. */
async function newTabOptions(grant) {
  const windowId =
    grant.window_id ??
    (await chrome.windows.getLastFocused({ windowTypes: ["normal"] }).catch(() => null))?.id;
  return { active: grant.side_panel === true, ...(windowId == null ? {} : { windowId }) };
}

export function endGrant(notify) {
  return serial(() => endGrantNow(notify));
}

async function endGrantNow(notify) {
  const grant = await getGrant();
  if (!grant) return;
  // Calls of this grant that still run stop at their next step.
  driver.grantEnded(grant.id);
  await chrome.storage.session.remove(GRANT_KEY);
  for (const tabId of grant.tabs) {
    await driver.detach(tabId);
    // Only tabs still in the chat's own group leave it.
    const tab = await chrome.tabs.get(tabId).catch(() => null);
    if (tab && grant.group_id != null && tab.groupId === grant.group_id)
      await chrome.tabs.ungroup(tabId).catch(() => {});
  }
  forgetPreview();
  if (notify) await notifyEnd(grant.chat_session_id);
}

/** Tell Onyx that an access ended; while offline, keep the stop for the next
 * connection. */
async function notifyEnd(chatSessionId) {
  const message = { type: "grant_ended", chat_session_id: chatSessionId };
  if (sendMessage(message)) return;
  const pending = await readSession(PENDING_ENDS_KEY, []);
  if (!pending.includes(chatSessionId))
    await chrome.storage.session.set({ [PENDING_ENDS_KEY]: [...pending, chatSessionId] });
}

async function sendPendingEnds() {
  const pending = await readSession(PENDING_ENDS_KEY, []);
  if (pending.length === 0) return;
  await chrome.storage.session.remove(PENDING_ENDS_KEY);
  const current = await getGrant();
  for (const chatSessionId of pending) {
    // A chat bound again since then keeps its new grant.
    if (current?.chat_session_id !== chatSessionId)
      sendMessage({ type: "grant_ended", chat_session_id: chatSessionId });
  }
}

/** Add a tab that the agent opened to the chat's grant. A tab opened for a
 * grant that ended meanwhile is let go. */
async function addTab(tabId, grantId) {
  const added = await serial(async () => {
    const grant = await getGrant();
    if (!grant || grant.id !== grantId) {
      await driver.detach(tabId);
      return false;
    }
    const tabs = [...new Set([...grant.tabs, tabId])];
    await setGrant({ ...grant, tabs, current: tabId });
    const groupId = await groupTabs([tabId], grant.group_id);
    await setGrant({ ...grant, tabs, current: tabId, group_id: groupId });
    void refreshStream();
    return true;
  });
  if (!added)
    throw new driver.OperationError("no_grant", "The user's access to Chrome for this chat ended.");
  await reportGrant();
}

function setCurrent(tabId, grantId) {
  return serial(async () => {
    const grant = await getGrant();
    if (grant && grant.id === grantId && grant.current !== tabId) {
      await setGrant({ ...grant, current: tabId });
      // The server shows and streams the tab that it was told is current.
      await sendGrant();
      void refreshStream();
    }
  });
}

export async function onTabRemoved(tabId) {
  driver.forgetTab(tabId);
  const changed = await serial(async () => {
    const grant = await getGrant();
    if (!grant || !grant.tabs.includes(tabId)) return false;
    const tabs = grant.tabs.filter((id) => id !== tabId);
    if (tabs.length === 0) {
      await endGrantNow(true);
      return false;
    }
    await setGrant({ ...grant, tabs, current: grant.current === tabId ? tabs[0] : grant.current });
    void refreshStream();
    return true;
  });
  if (changed) await reportGrant();
}

// The web panel shows who uses each tab.
driver.onControlChange(async (tabId) => {
  const grant = await getGrant();
  if (grant?.tabs.includes(tabId)) await reportGrant();
});

export async function onTabUpdated(tabId, changeInfo) {
  if (!changeInfo.url && !changeInfo.title) return;
  const grant = await getGrant();
  if (!grant?.tabs.includes(tabId)) return;
  if (changeInfo.url && tabId === grant.current) void refreshStream();
  await reportGrant();
}

/** A tab came to the front: a chat tab that moved to or from the back
 * changes the preview. */
export async function onTabActivated({ windowId }) {
  const grant = await getGrant();
  if (!grant) return;
  const inWindow = await Promise.all(
    grant.tabs.map((id) => chrome.tabs.get(id).catch(() => null))
  );
  if (!inWindow.some((tab) => tab?.windowId === windowId)) return;
  void refreshStream();
  await reportGrant();
}

/** The side panel of a window closed: its chat loses access. */
export function onSidePanelClosed(windowId) {
  return serial(async () => {
    const grant = await getGrant();
    if (grant?.side_panel && grant.window_id === windowId) await endGrantNow(true);
  });
}

/** The user closed Chrome's "is debugging this browser" bar: stop. */
export async function onDebuggerDetach(source, reason) {
  driver.forgetTab(source.tabId);
  const grant = await getGrant();
  if (!grant || !grant.tabs.includes(source.tabId)) return;
  if (reason === "canceled_by_user") await endGrant(true);
}

export function checkExpiry() {
  // Read and end in one turn, so a grant bound meanwhile stays.
  return serial(async () => {
    const grant = await getGrant();
    if (grant && grant.expires_at * 1000 <= Date.now()) await endGrantNow(true);
  });
}

/** Messages from the popup and Onyx pages. */
export function handleRuntimeMessage(request, sendResponse) {
  const respond = (promise) => {
    promise.then(
      (value) => sendResponse({ ok: true, value }),
      (error) => sendResponse({ ok: false, error: String(error.message ?? error) })
    );
    return true;
  };
  switch (request.action) {
    case BROWSER_MESSAGES.STOP:
      return respond(endGrant(true));
    case BROWSER_MESSAGES.WAKE:
      wake();
      return false;
    case BROWSER_MESSAGES.STATE:
      wake();
      return respond(
        (async () => ({
          status: await readSession(STATUS_KEY, { state: "offline" }),
          grant: await getGrant(),
        }))()
      );
    default:
      return false;
  }
}
