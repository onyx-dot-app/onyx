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
    case "end_grant":
      if ((await getGrant())?.chat_session_id === message.chat_session_id) await endGrant(false);
      break;
  }
}

// ---- commands ----

/** Store the sites that the command carries: the sites that the chat may use
 * now. Returns the updated grant, or null when the chat has no grant. */
async function takeOrigins(message) {
  const stored = await getGrant();
  if (!stored || stored.chat_session_id !== message.chat_session_id) return null;
  const grant = { ...stored, origins: message.origins ?? [] };
  // A ref into a frame of a site that the chat may no longer use goes.
  if ((stored.origins ?? []).some((origin) => !grant.origins.includes(origin)))
    driver.clearRefs();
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
    // A new tab uses none of the grant's tabs.
    const target = Number(params.tab ?? grant.current);
    const opensNewTab = message.method === "open" && params.newTab === true;
    if (!opensNewTab && grant.tabs.includes(target)) {
      const tab = await chrome.tabs.get(target).catch(() => null);
      if (tab && driver.isShared(grant, tab.url ?? "")) await driver.attach(target);
    }
    // The hooks act only on the grant that the command started with.
    const hooks = {
      addTab: (tabId) => addTab(tabId, grant.id),
      newTabOptions: () => newTabOptions(grant),
      setCurrent: (tabId) => setCurrent(tabId, grant.id, deadline),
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
    });
  }
  return tabs;
}

async function sendGrant() {
  const grant = await getGrant();
  // An ended grant reports nothing, also when it ends during the lookups.
  if (!grant || grant.expires_at * 1000 <= Date.now()) return;
  const tabs = await tabsFor(grant);
  if (grant.expires_at * 1000 <= Date.now()) return;
  // A current tab that closed during the lookup is not reported as current.
  const current = grant.current == null ? null : String(grant.current);
  sendMessage({
    type: "grant",
    grant: {
      chat_session_id: grant.chat_session_id,
      tabs,
      current: tabs.some((tab) => tab.id === current) ? current : null,
    },
  });
}

const reportGrant = () => serial(sendGrant);

/** Put a tab that is in no group into the chat's Onyx group; a tab in the
 * user's own group stays there. Returns the Onyx group's ID. */
async function groupTab(tabId, groupId) {
  // Chrome refuses tab edits while the user drags a tab.
  for (let attempt = 0; ; attempt += 1) {
    try {
      const tab = await chrome.tabs.get(tabId).catch(() => null);
      if (!tab || tab.groupId !== chrome.tabGroups.TAB_GROUP_ID_NONE) return groupId;
      // A group in another window would pull the tab back there.
      const group = groupId == null ? null : await chrome.tabGroups.get(groupId).catch(() => null);
      if (group?.windowId === tab.windowId) return await chrome.tabs.group({ tabIds: [tabId], groupId });
      // Without a window, Chrome makes the group in the focused window, which
      // can be a popup that takes no groups.
      const created = await chrome.tabs.group({
        tabIds: [tabId],
        createProperties: { windowId: tab.windowId },
      });
      await chrome.tabGroups.update(created, { title: "Onyx", color: "purple" });
      return created;
    } catch (error) {
      if (attempt < 10 && String(error?.message).includes("dragging")) {
        await new Promise((resolve) => setTimeout(resolve, 300));
        continue;
      }
      console.warn("[Onyx browser] Could not group tabs", error);
      return groupId;
    }
  }
}

/** A shared tab moved to another window joins an Onyx group there. */
export async function onTabAttached(tabId) {
  await serial(async () => {
    const grant = await getGrant();
    if (!grant?.tabs.includes(tabId)) return;
    await setGrant({ ...grant, group_id: await groupTab(tabId, grant.group_id) });
  });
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
}

/** Where the agent's new tabs open: the bound window, else the user's
 * focused one. A side panel chat shows the tab; a web chat opens it behind. */
async function newTabOptions(grant) {
  const windowId =
    grant.window_id ??
    (await chrome.windows.getLastFocused({ windowTypes: ["normal"] }).catch(() => null))?.id;
  return { active: grant.side_panel === true, ...(windowId == null ? {} : { windowId }) };
}

/** End the grant; with `grantId`, only that grant, so a stop queued before
 * another chat's bind leaves the new grant alone. */
export function endGrant(notify, grantId) {
  return serial(() => endGrantNow(notify, grantId));
}

async function endGrantNow(notify, grantId) {
  const grant = await getGrant();
  if (!grant || (grantId !== undefined && grant.id !== grantId)) return;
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
    // A tab that closed during its attach does not join the grant.
    if (!(await chrome.tabs.get(tabId).catch(() => null))) return "closed";
    const updated = { ...grant, tabs: [...new Set([...grant.tabs, tabId])], current: tabId };
    // Saved before grouping, so events meanwhile find the tab in the grant.
    await setGrant(updated);
    await setGrant({ ...updated, group_id: await groupTab(tabId, grant.group_id) });
    return true;
  });
  if (added === "closed")
    throw new driver.OperationError("failed", "The new tab closed before the agent could use it.");
  if (!added) throw accessEnded();
  await reportGrant();
}

function setCurrent(tabId, grantId, deadline = Infinity) {
  return serial(async () => {
    // A call past its deadline no longer speaks for the chat: a later call
    // may have picked another tab.
    if (Date.now() > deadline) return;
    const grant = await getGrant();
    if (grant?.id !== grantId || grant.current === tabId) return;
    await setGrant({ ...grant, current: tabId });
    // The server shows the tab that it was told is current.
    await sendGrant();
  });
}

export async function onTabRemoved(tabId) {
  driver.forgetTab(tabId);
  const changed = await serial(async () => {
    const grant = await getGrant();
    if (!grant?.tabs.includes(tabId)) return false;
    const tabs = grant.tabs.filter((id) => id !== tabId);
    // The chat keeps its access with no tab: its next browser_open opens one.
    const current = grant.current === tabId ? (tabs[0] ?? null) : grant.current;
    await setGrant({ ...grant, tabs, current, ...(tabs.length === 0 ? { group_id: null } : {}) });
    return true;
  });
  if (changed) await reportGrant();
}


export async function onTabUpdated(tabId, changeInfo) {
  if (!changeInfo.url && !changeInfo.title) return;
  const grant = await getGrant();
  if (!grant?.tabs.includes(tabId)) return;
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
  if (reason === "canceled_by_user" && grant?.tabs.includes(source.tabId)) await endGrant(true, grant.id);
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
