// The extension's link to Onyx for chat browser control: one websocket to the
// Onyx deployment, the commands of the chat bound to this Chrome, and that
// chat's grant. The server half is backend/onyx/browser_extension/relay.py.

import { BROWSER_MESSAGES, CHROME_SPECIFIC_STORAGE_KEYS } from "../utils/constants.js";
import { getOnyxDomain, getManagedSettings, getInstallationId } from "../utils/storage.js";
import * as driver from "./driver.js";

export const CONNECT_ALARM = "onyxBrowserConnect";
const GRANT_KEY = "onyxBrowserGrant";
const STATUS_KEY = "onyxBrowserStatus";
// Stops that Onyx has not heard yet: sent on the next welcome.
const PENDING_ENDS_KEY = "onyxBrowserPendingEnds";
const PING_MS = 20_000;
const MAX_BACKOFF_MS = 60_000;
const WAKE_MS = 5_000;
// A viewer keeps the preview alive this long after its last screencast message.
const SCREENCAST_MS = 15_000;
const FRAME_GAP_MS = 250;
// CSS px added around a covered frame
const COVER_MARGIN = 4;
// The relay's limits on a tab's title and URL
const MAX_TITLE_CHARS = 500;
const MAX_URL_CHARS = 2048;

/** A queue that runs its jobs one at a time; a failed job does not stop it. */
function queue() {
  let tail = Promise.resolve();
  return (job) => {
    const run = tail.then(job);
    tail = run.catch(() => {});
    return run;
  };
}

// Grant changes run one at a time, so a late write never brings back a grant
// that Stop removed, and a report never overtakes a Stop.
const serial = queue();
const streamQueue = queue();
const commandQueue = queue();

let socket = null;
let connecting = false;
let failures = 0;
let retryTimer = null;
let lastWake = 0;
// Each reconnect starts a new generation; an older connect attempt stops.
let generation = 0;

// ---- state in chrome.storage.session ----

async function readSession(key, fallback) {
  return (await chrome.storage.session.get(key))[key] ?? fallback;
}

const getGrant = () => readSession(GRANT_KEY, null);
const setGrant = (grant) => chrome.storage.session.set({ [GRANT_KEY]: grant });
const setStatus = (state) => chrome.storage.session.set({ [STATUS_KEY]: { state } });

async function controlDisabled() {
  const managed = await getManagedSettings();
  return managed[CHROME_SPECIFIC_STORAGE_KEYS.BROWSER_CONTROL_DISABLED] === true;
}

const accessEnded = () =>
  new driver.OperationError("no_grant", "The user's access to Chrome for this chat ended.");

const sameSites = (a, b) => a.length === b.length && a.every((origin) => b.includes(origin));

// ---- socket ----

function sendMessage(message) {
  if (socket?.readyState !== WebSocket.OPEN) return false;
  socket.send(JSON.stringify(message));
  return true;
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
  const stale = () => attempt !== generation;
  try {
    if (await controlDisabled()) {
      if (!stale()) await setStatus("disabled");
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
      await setStatus(await refusedState(response));
      scheduleRetry();
      return;
    }
    const { token } = await response.json();
    // A reconnect or a policy change while the token was on its way wins.
    if (stale() || (await controlDisabled()) || stale()) return;
    const ws = new WebSocket(
      `${domain.replace(/^http/, "ws")}/api/chat/browser/extension/ws?token=${encodeURIComponent(token)}`
    );
    socket = ws;
    let pinger = null;
    ws.onopen = async () => {
      ws.send(
        JSON.stringify({
          type: "hello",
          installation_id: await getInstallationId(),
          label: `Chrome on ${navigator.userAgentData?.platform || navigator.platform}`,
          version: chrome.runtime.getManifest().version,
        })
      );
      pinger = setInterval(() => {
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
      clearInterval(pinger);
      // An old socket's close leaves its replacement alone.
      if (socket !== ws) return;
      socket = null;
      // The admin switch or the account refused: Chrome leaves the chat's tabs.
      const refused = event.code === 4403;
      if (refused) void endGrant(false);
      void setStatus(refused ? "disabled" : "offline");
      scheduleRetry();
    };
  } catch {
    if (stale()) return;
    await setStatus("offline");
    scheduleRetry();
  } finally {
    if (!stale()) connecting = false;
  }
}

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
      await setStatus("connected");
      await sendPendingEnds();
      await reportGrant();
      break;
    case "command":
      void commandQueue(() => runCommand(message));
      break;
    case "bind":
      await serial(() => bind(message));
      await reportGrant();
      break;
    case "screencast":
      await watchPreview(message);
      break;
    case "end_grant":
      if ((await getGrant())?.chat_session_id === message.chat_session_id) await endGrant(false);
      break;
  }
}

// ---- live preview ----

let screencastUntil = 0;
let screencastTimer = null;
let streamingTab = null;
// The chat and sites of the server's last screencast message. An "Approve
// once" site leaves this list when its response ends, though it stays in the
// grant's command origins.
let preview = { chatSessionId: null, origins: [] };
// The screencast only tells that the page changed; each change takes one
// picture, at most one per FRAME_GAP_MS, the last one after the gap.
let changedTab = null;
let capturing = false;
let lastFrameAt = 0;
// The last screencast frame. A picture makes Chrome send the same frame
// again, which is no change.
let lastChange = null;

async function watchPreview(message) {
  const grant = await getGrant();
  if (!grant || grant.chat_session_id !== message.chat_session_id) return;
  preview = { chatSessionId: grant.chat_session_id, origins: message.origins ?? [] };
  screencastUntil = Date.now() + SCREENCAST_MS;
  clearTimeout(screencastTimer);
  screencastTimer = setTimeout(refreshStream, SCREENCAST_MS + 50);
  await refreshStream();
}

/** The grant with the preview's sites while a viewer watches and its current
 * tab may stream, else null. The tab must be in front, as Chrome does not
 * paint a background tab, and on a shared site, as attaching shows Chrome's
 * debugging bar. The preview of another chat has no sites. */
async function previewGrant() {
  const grant = await getGrant();
  if (!grant || grant.current == null || Date.now() >= screencastUntil) return null;
  const shown = {
    ...grant,
    origins: preview.chatSessionId === grant.chat_session_id ? preview.origins : [],
  };
  const tab = await chrome.tabs.get(grant.current).catch(() => null);
  return tab?.active && driver.isShared(shown, tab.url ?? "") ? shown : null;
}

/** Stream the grant's current tab while it may stream; stop otherwise or
 * when the current tab changes. */
function refreshStream() {
  return streamQueue(async () => {
    const wantedTab = async () => (await previewGrant())?.current ?? null;
    const wanted = await wantedTab();
    if (wanted === streamingTab) return;
    if (streamingTab !== null) await driver.stopScreencast(streamingTab);
    streamingTab = null;
    // A Stop can end the grant while the old stream stops.
    if (wanted === null || (await wantedTab()) !== wanted) return;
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
    if ((await wantedTab()) !== wanted) {
      await driver.stopScreencast(wanted);
      streamingTab = null;
      if (!(await getGrant())?.tabs.includes(wanted)) await driver.detach(wanted);
    }
  });
}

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
  if (grant?.current !== tabId) return;
  // Frames from other sites are covered before the picture leaves Chrome.
  const picture = await driver.capturePreview(grant, tabId);
  if (!picture) return;
  const data = await coverFrames(picture.data, picture.width, picture.boxes);
  // A Stop or a change of sites or tab while the picture was taken drops it.
  const latest = await previewGrant();
  if (
    latest?.id !== grant.id ||
    latest.current !== tabId ||
    !sameSites(latest.origins, grant.origins)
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

/** Store the sites that the command carries: the sites that the chat may use
 * now. Returns the updated grant, or null when the chat has no grant. */
async function takeOrigins(message) {
  const stored = await getGrant();
  if (!stored || stored.chat_session_id !== message.chat_session_id) return null;
  const grant = { ...stored, origins: message.origins ?? [] };
  await setGrant(grant);
  // A site allowed just now shows its tabs' titles and URLs.
  if (!sameSites(grant.origins, stored.origins ?? [])) await sendGrant();
  return grant;
}

async function runCommand(message) {
  const deadline = message.deadline * 1000;
  const params = message.params ?? {};
  let reply;
  try {
    if (deadline <= Date.now())
      throw new driver.OperationError("timeout", "The call expired before Chrome could start it.");
    const grant = await serial(() => takeOrigins(message));
    if (!grant)
      throw new driver.OperationError(
        "no_grant",
        "The user's Chrome is no longer connected to this chat."
      );
    if (grant.expires_at * 1000 <= Date.now()) {
      await endGrant(true);
      throw accessEnded();
    }
    // Tabs attach on demand; the driver attaches the rest that it touches.
    const target = Number(params.tab ?? grant.current);
    if (grant.tabs.includes(target)) {
      const tab = await chrome.tabs.get(target).catch(() => null);
      if (tab && driver.isShared(grant, tab.url ?? "")) await driver.attach(target);
    }
    // The hooks act only on the grant that the command started with.
    const hooks = {
      addTab: (tabId) => addTab(tabId, grant.id),
      newTabOptions: () => newTabOptions(grant),
      setCurrent: (tabId) => setCurrent(tabId, grant.id),
    };
    const work = driver.call(grant, message.method, params, hooks, deadline);
    work.catch(() => {});
    // The server stops waiting at the deadline; a call never holds the queue past it.
    let timer;
    const expired = new Promise((_, reject) => {
      const error = new driver.OperationError(
        "timeout",
        "Chrome did not finish in time. Check the page before you retry."
      );
      timer = setTimeout(reject, Math.max(0, deadline - Date.now()), error);
    });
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

const reportGrant = () => serial(sendGrant);

/** Put a tab that is in no group into the chat's Onyx group; a tab in the
 * user's own group stays there. Returns the Onyx group's ID. */
async function groupTab(tabId, groupId) {
  try {
    const tab = await chrome.tabs.get(tabId).catch(() => null);
    if (tab?.groupId !== chrome.tabGroups.TAB_GROUP_ID_NONE) return groupId;
    if (groupId != null && (await chrome.tabGroups.get(groupId).catch(() => null)))
      return await chrome.tabs.group({ tabIds: [tabId], groupId });
    // Without a window, Chrome makes the group in the focused window, which
    // can be a popup that takes no groups.
    const created = await chrome.tabs.group({
      tabIds: [tabId],
      createProperties: { windowId: tab.windowId },
    });
    await chrome.tabGroups.update(created, { title: "Onyx", color: "purple" });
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
    // Saved before grouping, so events meanwhile find the tab in the grant.
    await setGrant(grant);
    grant.group_id = await groupTab(tabId, grant.group_id);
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
  preview = { chatSessionId: null, origins: [] };
  lastChange = null;
  screencastUntil = 0;
  void refreshStream();
  if (notify) await notifyEnd(grant.chat_session_id);
}

/** Tell Onyx that an access ended; while offline, keep the stop for the next
 * connection. */
async function notifyEnd(chatSessionId) {
  if (sendMessage({ type: "grant_ended", chat_session_id: chatSessionId })) return;
  const pending = await readSession(PENDING_ENDS_KEY, []);
  if (!pending.includes(chatSessionId))
    await chrome.storage.session.set({ [PENDING_ENDS_KEY]: [...pending, chatSessionId] });
}

async function sendPendingEnds() {
  const pending = await readSession(PENDING_ENDS_KEY, []);
  if (pending.length === 0) return;
  await chrome.storage.session.remove(PENDING_ENDS_KEY);
  const current = await getGrant();
  // A chat bound again since then keeps its new grant.
  for (const chatSessionId of pending)
    if (current?.chat_session_id !== chatSessionId)
      sendMessage({ type: "grant_ended", chat_session_id: chatSessionId });
}

/** Add a tab that the agent opened to the chat's grant. A tab opened for a
 * grant that ended meanwhile is let go. */
async function addTab(tabId, grantId) {
  const added = await serial(async () => {
    const grant = await getGrant();
    if (grant?.id !== grantId) {
      await driver.detach(tabId);
      return false;
    }
    const updated = { ...grant, tabs: [...new Set([...grant.tabs, tabId])], current: tabId };
    // Saved before grouping, so events meanwhile find the tab in the grant.
    await setGrant(updated);
    await setGrant({ ...updated, group_id: await groupTab(tabId, grant.group_id) });
    void refreshStream();
    return true;
  });
  if (!added) throw accessEnded();
  await reportGrant();
}

function setCurrent(tabId, grantId) {
  return serial(async () => {
    const grant = await getGrant();
    if (grant?.id !== grantId || grant.current === tabId) return;
    await setGrant({ ...grant, current: tabId });
    // The server shows and streams the tab that it was told is current.
    await sendGrant();
    void refreshStream();
  });
}

export async function onTabRemoved(tabId) {
  driver.forgetTab(tabId);
  const changed = await serial(async () => {
    const grant = await getGrant();
    if (!grant?.tabs.includes(tabId)) return false;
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
  if ((await getGrant())?.tabs.includes(tabId)) await reportGrant();
});

export async function onTabUpdated(tabId, changeInfo) {
  if (!changeInfo.url && !changeInfo.title) return;
  const grant = await getGrant();
  if (!grant?.tabs.includes(tabId)) return;
  if (changeInfo.url && tabId === grant.current) void refreshStream();
  await reportGrant();
}

/** A tab came to the front: a chat tab in that window may have moved to or
 * from the back, which changes the preview. */
export async function onTabActivated({ windowId }) {
  const grant = await getGrant();
  if (!grant) return;
  const tabs = await Promise.all(grant.tabs.map((id) => chrome.tabs.get(id).catch(() => null)));
  if (!tabs.some((tab) => tab?.windowId === windowId)) return;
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
  if (reason === "canceled_by_user" && grant?.tabs.includes(source.tabId)) await endGrant(true);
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
        Promise.all([readSession(STATUS_KEY, { state: "offline" }), getGrant()]).then(
          ([status, grant]) => ({ status, grant })
        )
      );
    default:
      return false;
  }
}
