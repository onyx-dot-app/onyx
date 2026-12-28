// The extension's link to Onyx for chat browser control: one websocket to the
// Onyx deployment, the commands of the chat bound to this Chrome, and that
// chat's grant. The server half is backend/onyx/browser_extension/relay.py.

import {
  BROWSER_MESSAGES,
  CHROME_SPECIFIC_STORAGE_KEYS,
} from "../utils/constants.js";
import {
  getOnyxDomain,
  getManagedSettings,
  getInstallationId,
} from "../utils/storage.js";
import * as driver from "./driver.js";

export const CONNECT_ALARM = "onyxBrowserConnect";
const GRANT_KEY = "onyxBrowserGrant";
const STATUS_KEY = "onyxBrowserStatus";
// Stops that Onyx has not heard yet: sent on the next welcome.
const PENDING_ENDS_KEY = "onyxBrowserPendingEnds";
// The Onyx group that each panel made, by its tab ID
const PANEL_GROUPS_KEY = "onyxPanelGroups";
// The group that each tab belonged to before its panel opened
const PREVIOUS_GROUPS_KEY = "onyxPreviousGroups";
// A domain without chat browser control, and when to ask it again. Kept in
// storage, so a restarted worker does not ask it every minute.
const UNSUPPORTED_KEY = "onyxBrowserUnsupported";
const PING_MS = 20_000;
const MAX_BACKOFF_MS = 60_000;
const WAKE_MS = 5_000;
// A server without chat browser control (Onyx before 6.0) is asked again
// this often, or when the user opens the side panel.
const UNSUPPORTED_RETRY_MS = 60 * 60_000;
// The relay's limits on a tab's title and URL
const MAX_TITLE_CHARS = 500;
// The server's limit of a grant's tabs (GrantReport.tabs)
const MAX_GRANT_TABS = 50;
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
// Tab grouping runs one tab at a time, outside `serial`: two tabs of one
// window then share one Onyx group, and a drag's retries never hold up Stop.
const groupQueue = queue();

let socket = null;
let connecting = false;
let failures = 0;
let retryTimer = null;
let lastWake = 0;
// A wake during a connect attempt: connect again when that attempt ends.
let wakePending = false;
// Each reconnect starts a new generation; an older connect attempt stops.
let generation = 0;

// ---- state in chrome.storage.session ----

async function readSession(key, fallback) {
  return (await chrome.storage.session.get(key))[key] ?? fallback;
}

const getGrant = () => readSession(GRANT_KEY, null);
const setGrant = (grant) => chrome.storage.session.set({ [GRANT_KEY]: grant });
const setStatus = (state) =>
  chrome.storage.session.set({ [STATUS_KEY]: { state } });

async function controlDisabled() {
  const managed = await getManagedSettings();
  return (
    managed[CHROME_SPECIFIC_STORAGE_KEYS.BROWSER_CONTROL_DISABLED] === true
  );
}

const accessEnded = () =>
  new driver.OperationError(
    "no_grant",
    "The user's access to Chrome for this chat ended."
  );

const sameSites = (a, b) =>
  a.length === b.length && a.every((origin) => b.includes(origin));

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
  retryTimer = setTimeout(
    connect,
    Math.min(1000 * 2 ** failures, MAX_BACKOFF_MS)
  );
}

/** The status for a refused token request. A 403 is also the admin switch. */
async function refusedState(response) {
  if (response.status === 403) {
    const body = await response.json().catch(() => null);
    if (body?.error_code === "FEATURE_DISABLED") return "disabled";
  }
  // No such endpoint: the server predates chat browser control.
  if (response.status === 404) return "unsupported";
  return response.status === 401 || response.status === 403
    ? "signed_out"
    : "offline";
}

/** Chrome lacks the permissions for browser control; the popup hides it. */
export async function markUnavailable() {
  await setStatus("unsupported");
}

export async function connect() {
  // Without the debugger permission Chrome cannot run the chat's commands.
  if (socket || connecting || !chrome.debugger) return;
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
    const unsupported = await readSession(UNSUPPORTED_KEY, null);
    if (stale()) return;
    if (unsupported?.domain === domain && Date.now() < unsupported.until)
      return;
    const response = await fetch(`${domain}/api/chat/browser/extension/token`, {
      method: "POST",
      credentials: "include",
    });
    if (stale()) return;
    if (!response.ok) {
      const state = await refusedState(response);
      await setStatus(state);
      // A reconnect meanwhile owns the retry state.
      if (stale()) return;
      if (state === "unsupported") {
        await chrome.storage.session.set({
          [UNSUPPORTED_KEY]: {
            domain,
            until: Date.now() + UNSUPPORTED_RETRY_MS,
          },
        });
        clearTimeout(retryTimer);
      } else scheduleRetry();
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
        if (ws.readyState === WebSocket.OPEN)
          ws.send(JSON.stringify({ type: "ping" }));
      }, PING_MS);
    };
    ws.onmessage = (event) => {
      let message;
      try {
        message = JSON.parse(event.data);
      } catch {
        return;
      }
      void handleMessage(message).catch((error) =>
        console.error("[Onyx browser]", error)
      );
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
    if (!stale()) {
      connecting = false;
      if (wakePending && !socket) {
        wakePending = false;
        void connect();
      }
    }
  }
}

/** Connect now when the user is looking, for example after an admin turns
 * the feature back on, instead of at the end of the backoff. */
function wake() {
  if (socket || Date.now() - lastWake < WAKE_MS) return;
  lastWake = Date.now();
  failures = 0;
  clearTimeout(retryTimer);
  void chrome.storage.session.remove(UNSUPPORTED_KEY).then(() => {
    // The attempt in progress can stop on the pause it read before the removal.
    if (connecting) wakePending = true;
    else void connect();
  });
}

export async function reconnect() {
  generation += 1;
  socket?.close();
  socket = null;
  connecting = false;
  wakePending = false;
  failures = 0;
  // Another domain can be a newer server.
  await chrome.storage.session.remove(UNSUPPORTED_KEY);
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
      // Checked in the queue, so a bind of another chat meanwhile stays.
      await serial(async () => {
        if ((await getGrant())?.chat_session_id === message.chat_session_id)
          await endGrantNow(false);
      });
      break;
    case "show_tab":
      // In the queue, so it shows the grant of a bind that came before it.
      await serial(() => showTab(message.chat_session_id));
      break;
  }
}

// Brings the chat's current tab and its window to the front.
async function showTab(chatSessionId) {
  const grant = await getGrant();
  if (grant?.chat_session_id !== chatSessionId || grant.current == null) return;
  const tab = await chrome.tabs
    .update(grant.current, { active: true })
    .catch(() => null);
  if (tab)
    await chrome.windows
      .update(tab.windowId, { focused: true })
      .catch(() => {});
}

// ---- commands ----

/** Store the sites that the command carries: the sites that the chat may use
 * now. Returns the updated grant, or null when the chat has no grant. */
async function takeOrigins(message) {
  const stored = await getGrant();
  if (!stored || stored.chat_session_id !== message.chat_session_id)
    return null;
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
  let timer;
  try {
    if (deadline <= Date.now())
      throw new driver.OperationError(
        "timeout",
        "The call expired before Chrome could start it."
      );
    // The server stops waiting at the deadline; a call, its setup included,
    // never holds the queue past it.
    const expired = new Promise((_, reject) => {
      const error = new driver.OperationError(
        "timeout",
        "Chrome did not finish in time. Check the page before you retry."
      );
      timer = setTimeout(reject, Math.max(0, deadline - Date.now()), error);
    });
    const work = (async () => {
      // A call that waited in the queue past its deadline changes nothing.
      const grant = await serial(() =>
        deadline <= Date.now() ? undefined : takeOrigins(message)
      );
      if (grant === undefined)
        throw new driver.OperationError(
          "timeout",
          "The call expired before Chrome could start it."
        );
      if (!grant)
        throw new driver.OperationError(
          "no_grant",
          "The user's Chrome is no longer connected to this chat."
        );
      if (grant.expires_at * 1000 <= Date.now()) {
        await checkExpiry();
        throw accessEnded();
      }
      // Tabs attach on demand; the driver attaches the rest that it touches.
      // A new tab uses none of the grant's tabs.
      const target = Number(params.tab ?? grant.current);
      const opensNewTab = message.method === "open" && params.newTab === true;
      if (!opensNewTab && grant.tabs.includes(target)) {
        const tab = await chrome.tabs.get(target).catch(() => null);
        if (tab && driver.pageShared(grant, tab.url ?? "")) {
          await driver.attach(target);
          // A Stop during the attach leaves no attachment behind, unless a
          // newer grant holds the tab now and uses that attachment.
          const current = await getGrant();
          if (current?.id !== grant.id) {
            if (!current?.tabs.includes(target)) await driver.detach(target);
            throw accessEnded();
          }
        }
      }
      // The hooks act only on the grant that the command started with.
      const hooks = {
        addTab: (tabId) => addTab(tabId, grant.id),
        newTabOptions: () => newTabOptions(grant),
        setCurrent: (tabId) => setCurrent(tabId, grant.id, deadline),
      };
      return driver.call(grant, message.method, params, hooks, deadline);
    })();
    work.catch(() => {});
    const result = await Promise.race([work, expired]);
    reply = { ok: true, result };
  } catch (error) {
    reply = {
      ok: false,
      error: {
        code: error.code ?? "failed",
        message: String(error.message ?? error).slice(0, 2000),
      },
    };
  } finally {
    clearTimeout(timer);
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

/** A panel always creates a group. A chat only groups ungrouped tabs. */
async function groupTab(
  tabId,
  { groupIds = [], stillOwned = async () => true, fresh = false } = {}
) {
  // Chrome refuses tab edits while the user drags a tab.
  for (let attempt = 0; ; attempt += 1) {
    if (!(await stillOwned())) return groupIds;
    try {
      const tab = await chrome.tabs.get(tabId).catch(() => null);
      if (!tab || (!fresh && tab.groupId !== chrome.tabGroups.TAB_GROUP_ID_NONE))
        return groupIds;
      // A group in another window would pull the tab back there.
      for (const groupId of groupIds) {
        const group = await chrome.tabGroups.get(groupId).catch(() => null);
        if (group?.windowId === tab.windowId) {
          await chrome.tabs.group({ tabIds: [tabId], groupId });
          return groupIds;
        }
      }
      // Without a window, Chrome makes the group in the focused window, which
      // can be a popup that takes no groups.
      const created = await chrome.tabs.group({
        tabIds: [tabId],
        createProperties: { windowId: tab.windowId },
      });
      // The group is the chat's even when Chrome refuses its name.
      await chrome.tabGroups
        .update(created, { title: "Onyx", color: "purple" })
        .catch((error) =>
          console.warn("[Onyx browser] Could not name the group", error)
        );
      return [...groupIds, created];
    } catch (error) {
      if (attempt < 10 && String(error?.message).includes("dragging")) {
        await new Promise((resolve) => setTimeout(resolve, 300));
        continue;
      }
      console.warn("[Onyx browser] Could not group tabs", error);
      return groupIds;
    }
  }
}

/** Group a tab of the grant in `groupQueue`. Each job reads the chat's
 * groups after the job before it saved its own. A tab that the grant lost
 * meanwhile leaves the group that it got. */
function groupInBackground(tabId, grantId, move) {
  return groupQueue(() => groupNow(tabId, grantId, move));
}

async function groupNow(tabId, grantId, move) {
  // A job for an older move of the tab, or for an ended grant, stops.
  const owned = async () => {
    if (move !== undefined && tabMoves.get(tabId) !== move) return null;
    const grant = await getGrant();
    return grant?.id === grantId &&
      grant.tabs.includes(tabId) &&
      grant.expires_at * 1000 > Date.now()
      ? grant
      : null;
  };
  const grant = await owned();
  if (!grant) return;
  // The panel owns its group, so ending the grant must leave it intact.
  const groups = await readSession(PANEL_GROUPS_KEY, {});
  const panelGroup = grant.side_panel ? groups[grant.panel_tab_id] : undefined;
  const groupIds = await groupTab(tabId, {
    groupIds: [
      ...(panelGroup === undefined ? [] : [panelGroup]),
      ...(grant.group_ids ?? []),
    ],
    stillOwned: owned,
  });
  await serial(async () => {
    const current = await owned();
    if (current) {
      const own = groupIds.filter((groupId) => groupId !== panelGroup);
      await setGrant({
        ...current,
        group_ids: [...new Set([...(current.group_ids ?? []), ...own])],
      });
      return;
    }
    const tab = await chrome.tabs.get(tabId).catch(() => null);
    if (tab && groupIds.includes(tab.groupId))
      await chrome.tabs.ungroup(tabId).catch(() => {});
  });
}

// Each move of a tab to another window, so an older grouping job stops
const tabMoves = new Map();

/** A shared tab moved to another window joins an Onyx group there. */
export async function onTabAttached(tabId) {
  const move = (tabMoves.get(tabId) ?? 0) + 1;
  tabMoves.set(tabId, move);
  const grant = await getGrant();
  if (grant?.tabs.includes(tabId))
    await groupInBackground(tabId, grant.id, move);
}

/** Bind a chat to this Chrome. Another chat's grant ends first. The agent
 * attaches to a tab only when it first needs it. */
async function bind(message) {
  let grant = await getGrant();
  let panelTabId = null;
  if (message.side_panel === true) {
    // Restoring a chat omits tab_id. Its panel can own a different tab
    // from the one the agent is currently using.
    panelTabId = message.tab_id;
    if (
      panelTabId == null &&
      grant?.side_panel &&
      grant.chat_session_id === message.chat_session_id
    ) {
      panelTabId = grant.panel_tab_id;
    }
    if (panelTabId == null || !sidePanelOpen(panelTabId)) {
      await notifyEnd(message.chat_session_id);
      return;
    }
  }
  if (grant && grant.chat_session_id !== message.chat_session_id) {
    await endGrantNow(false);
    grant = null;
  }
  grant = {
    id: crypto.randomUUID(),
    tabs: [],
    current: null,
    origins: [],
    group_ids: [],
    ...grant,
    chat_session_id: message.chat_session_id,
    chat_title: message.chat_title,
    expires_at: message.expires_at,
    window_id: message.window_id ?? null,
    side_panel: message.side_panel === true,
    panel_tab_id: panelTabId,
  };
  const tabId = message.tab_id;
  const tab =
    tabId == null ? null : await chrome.tabs.get(tabId).catch(() => null);
  // Only a page with a web site joins: a blank or browser page may hold
  // another site's content, and has no site that Onyx can ask about.
  if (tab && driver.originOf(tab.url ?? "")) {
    if (!grant.tabs.includes(tabId)) {
      // The oldest tabs leave, so the grant stays in the server's limit.
      const dropped = grant.tabs.slice(
        0,
        Math.max(0, grant.tabs.length - (MAX_GRANT_TABS - 1))
      );
      for (const id of dropped) await releaseTab(grant, id);
      grant.tabs = [...grant.tabs.filter((id) => !dropped.includes(id)), tabId];
    }
    grant.current = tabId;
  }
  await setGrant(grant);
  // Runs after this bind leaves the queue.
  if (grant.tabs.includes(tabId)) void groupInBackground(tabId, grant.id);
}

/** Where the agent's new tabs open: the bound window, else the user's
 * focused one. A side panel chat shows the tab; a web chat opens it behind. */
async function newTabOptions(grant) {
  const panelTab = grant.side_panel
    ? await chrome.tabs.get(grant.panel_tab_id).catch(() => null)
    : null;
  const windowId =
    panelTab?.windowId ??
    grant.window_id ??
    (
      await chrome.windows
        .getLastFocused({ windowTypes: ["normal"] })
        .catch(() => null)
    )?.id;
  return {
    active: grant.side_panel === true,
    ...(windowId == null ? {} : { windowId }),
  };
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
  for (const tabId of grant.tabs) await releaseTab(grant, tabId);
  if (notify) await notifyEnd(grant.chat_session_id);
}

/** Detach a tab of the grant; a tab still in one of the chat's own groups
 * leaves it. */
async function releaseTab(grant, tabId) {
  await driver.detach(tabId);
  const tab = await chrome.tabs.get(tabId).catch(() => null);
  if (tab && (grant.group_ids ?? []).includes(tab.groupId))
    await chrome.tabs.ungroup(tabId).catch(() => {});
}

/** Tell Onyx that an access ended; while offline, keep the stop for the next
 * connection. */
async function notifyEnd(chatSessionId) {
  if (sendMessage({ type: "grant_ended", chat_session_id: chatSessionId }))
    return;
  const pending = await readSession(PENDING_ENDS_KEY, []);
  if (!pending.includes(chatSessionId))
    await chrome.storage.session.set({
      [PENDING_ENDS_KEY]: [...pending, chatSessionId],
    });
}

function sendPendingEnds() {
  return serial(async () => {
    const pending = await readSession(PENDING_ENDS_KEY, []);
    if (pending.length === 0) return;
    const current = await getGrant();
    // A chat bound again since then keeps its new grant; a stop that the
    // socket did not take waits for the next connection.
    const unsent = pending.filter(
      (chatSessionId) =>
        current?.chat_session_id !== chatSessionId &&
        !sendMessage({ type: "grant_ended", chat_session_id: chatSessionId })
    );
    if (unsent.length > 0)
      await chrome.storage.session.set({ [PENDING_ENDS_KEY]: unsent });
    else await chrome.storage.session.remove(PENDING_ENDS_KEY);
  });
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
    await setGrant({
      ...grant,
      tabs: [...new Set([...grant.tabs, tabId])],
      current: tabId,
    });
    return true;
  });
  if (added === "closed")
    throw new driver.OperationError(
      "failed",
      "The new tab closed before the agent could use it."
    );
  if (!added) throw accessEnded();
  void groupInBackground(tabId, grantId);
  await reportGrant();
}

function setCurrent(tabId, grantId, deadline = Infinity) {
  return serial(async () => {
    // A call past its deadline no longer speaks for the chat: a later call
    // may have picked another tab.
    if (Date.now() > deadline) return;
    const grant = await getGrant();
    // A tab closed meanwhile does not come back as the current one.
    if (
      grant?.id !== grantId ||
      !grant.tabs.includes(tabId) ||
      grant.current === tabId
    )
      return;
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
    await setGrant({
      ...grant,
      tabs,
      current,
      ...(tabs.length === 0 ? { group_ids: [] } : {}),
    });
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

// Whether a tab's side panel is open; the service worker holds the ports.
let sidePanelOpen = () => true;
export function setSidePanelCheck(check) {
  sidePanelOpen = check;
}

/** Queue cleanup before a quick reopen can create the next group. */
export function onSidePanelClosed(tabId) {
  const ended = serial(async () => {
    const grant = await getGrant();
    if (grant?.side_panel && grant.panel_tab_id === tabId)
      await endGrantNow(true);
  });
  return groupQueue(async () => {
    await ended;
    const stored = await readSession(PANEL_GROUPS_KEY, {});
    const groupId = stored[tabId];
    if (groupId === undefined) return;
    const previous = await readSession(PREVIOUS_GROUPS_KEY, {});
    const { [tabId]: original, ...others } = previous;
    const { [tabId]: _closed, ...rest } = stored;
    const tabs = await chrome.tabs.query({ groupId }).catch(() => []);
    if (tabs.length > 0)
      await chrome.tabs.ungroup(tabs.map((tab) => tab.id)).catch(() => {});
    // A tab the user moved out of our group stays where they put it.
    const owner = tabs.find((tab) => tab.id === tabId);
    if (owner && original) {
      const group = await chrome.tabGroups.get(original.id).catch(() => null);
      if (group?.windowId === owner.windowId) {
        await chrome.tabs.group({ tabIds: [tabId], groupId: group.id }).catch(() => {});
      } else if (original.restore && !group) {
        // Chrome removes a group when its only tab leaves it.
        const restored = await chrome.tabs.group({
          tabIds: [tabId],
          createProperties: { windowId: owner.windowId },
        }).catch(() => null);
        if (restored !== null) {
          // Later closes must join the replacement, whose ID Chrome chose.
          for (const entry of Object.values(others)) {
            if (entry.id === original.id) {
              entry.id = restored;
              entry.restore = null;
            }
          }
          await chrome.tabGroups.update(restored, original.restore).catch(() => {});
        }
      }
    }
    await chrome.storage.session.set({
      [PANEL_GROUPS_KEY]: rest,
      [PREVIOUS_GROUPS_KEY]: others,
    });
  });
}

/** A new panel owns a new group, even on a tab another chat opened. */
export function onSidePanelOpened(tabId) {
  return groupQueue(async () => {
    const tab = await chrome.tabs.get(tabId).catch(() => null);
    if (!tab) return;
    const stored = await readSession(PANEL_GROUPS_KEY, {});
    // A service worker restart reconnects the same live panel.
    if (stored[tabId] !== undefined) return;
    const previous = await readSession(PREVIOUS_GROUPS_KEY, {});
    delete previous[tabId];
    if (tab.groupId !== chrome.tabGroups.TAB_GROUP_ID_NONE) {
      const group = await chrome.tabGroups.get(tab.groupId).catch(() => null);
      if (group) {
        const owned = Object.values(stored).includes(group.id) ||
          (await getGrant())?.group_ids?.includes(group.id);
        const members = await chrome.tabs.query({ groupId: group.id });
        previous[tabId] = { id: group.id, restore: null };
        if (!owned && members.length === 1) {
          // Chrome deletes the empty group. Any of its panels may close first.
          for (const entry of Object.values(previous)) {
            if (entry.id === group.id)
              entry.restore = { title: group.title, color: group.color };
          }
        }
      }
    }
    const [made] = await groupTab(tabId, { fresh: true });
    if (made === undefined) return;
    await chrome.storage.session.set({
      [PANEL_GROUPS_KEY]: { ...stored, [tabId]: made },
      [PREVIOUS_GROUPS_KEY]: previous,
    });
  });
}

/** The user closed Chrome's "is debugging this browser" bar: stop. */
export async function onDebuggerDetach(source, reason) {
  driver.forgetTab(source.tabId);
  const grant = await getGrant();
  if (reason === "canceled_by_user" && grant?.tabs.includes(source.tabId))
    await endGrant(true, grant.id);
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
      (error) =>
        sendResponse({ ok: false, error: String(error.message ?? error) })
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
        Promise.all([
          readSession(STATUS_KEY, { state: "offline" }),
          getGrant(),
        ]).then(([status, grant]) => ({ status, grant }))
      );
    default:
      return false;
  }
}
