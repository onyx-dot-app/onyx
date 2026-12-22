// Drives the tabs that the user shared with a chat, through the Chrome
// DevTools Protocol (chrome.debugger). It answers the same methods, with the
// same result shapes, as the browser service in the chat VM
// (deployment/craft-runtime/browser-service/src/service.ts).

const DEFAULT_TIMEOUT_MS = 15_000;
const MAX_SNAPSHOT_CHARS = 20_000;
const MAX_TABS = 8;
const POLL_MS = 100;
// Time that a child frame has to answer one text check
const FRAME_ANSWER_MS = 1_000;
// User input in a tab holds it this long after the last input.
const HUMAN_HOLD_MS = 3_000;
// Input events up to this long after an agent dispatch are the agent's.
const AGENT_INPUT_MARGIN_MS = 400;
const HUMAN_BINDING = "__onyxHumanInput";

export class OperationError extends Error {
  constructor(code, message) {
    super(message);
    this.code = code;
  }
}

const invalid = (message) => new OperationError("invalid_argument", message);
const fail = (message) => new OperationError("failed", message);
const grantEndedError = () => new OperationError("no_grant", "The user's access to Chrome for this chat ended.");
const dialogPending = () =>
  new OperationError(
    "dialog_pending",
    "A browser dialog is pending. Read browser_status and use browser_dialog first."
  );
const outsideFrame = () =>
  fail("That part of the page is a frame from a site that this chat may not use. Ask the user to do this step.");
const staleRef = () =>
  new OperationError(
    "stale_ref",
    "This element ref is stale or belongs to another tab. Take a fresh snapshot and use its refs."
  );
const passwordRefused = () => fail("Onyx does not type into password fields. Ask the user to type it.");
const outsideMessage = (url) =>
  `${originOf(url) ?? url} is not a site that this chat may use yet. ` +
  "Open the page URL with browser_open, so Onyx asks the user to allow the site.";

// Match the clock used by event timestamps in the page.
const inputTime = () => performance.timeOrigin + performance.now();

function humanControlError(tabId) {
  const seconds = Math.max(1, Math.ceil(((tabStates.get(tabId)?.humanUntil ?? 0) - inputTime()) / 1000));
  return new OperationError(
    "human_control",
    `A click or key press paused actions on this tab. Wait about ${seconds} seconds, then check the page before retrying. ` +
      "The user can keep watching. Moving the pointer or scrolling does not pause actions."
  );
}

// The extension's isolated world in each frame. Pages cannot see or call
// what runs there.
const WORLD = "onyx";

// Reports trusted user input in a frame. It runs in WORLD, in each frame of
// the page at attach and in each new document after.
const HUMAN_INPUT_SCRIPT = `(() => {
  if (globalThis.__onyxHumanHooked) return;
  globalThis.__onyxHumanHooked = true;
  for (const type of ["pointerdown", "keydown"]) {
    addEventListener(type, (event) => {
      if (!event.isTrusted) return;
      try { ${HUMAN_BINDING}(String(performance.timeOrigin + event.timeStamp)); } catch {}
    }, true);
  }
})()`;

// The focused element through open shadow roots and same-origin frames, or
// null for the body. Focus in a frame of another origin stops at its iframe.
const ACTIVE_ELEMENT = `(() => {
  let element = document.activeElement;
  for (;;) {
    if (element?.shadowRoot?.activeElement) element = element.shadowRoot.activeElement;
    else if (element?.contentDocument?.activeElement) element = element.contentDocument.activeElement;
    else break;
  }
  return element === document.body ? null : element;
})()`;

// ---- tab state and listeners ----

// Per tab: refs of the last snapshot, a pending dialog, and who acts.
const tabStates = new Map();
// Grants that ended while one of their calls still ran.
const endedGrants = new Set();
let refGeneration = 0;

function stateOf(tabId) {
  if (!tabStates.has(tabId)) {
    tabStates.set(tabId, {
      refs: new Map(),
      // Counts the clears of refs, so a snapshot of an older page sets none
      refClears: 0,
      // Counts the snapshots that started, so only the newest one sets refs
      snapshots: 0,
      // Counts the documents that commit in the tab, and the page's own
      // same-document moves, for a history move's wait
      commits: 0,
      // Counts the top-level page's commits and same-document moves only
      pageCommits: 0,
      // The tab's own frame, read when the driver attaches
      mainFrameId: null,
      // The agent cursor's world in the top document, until it navigates,
      // and its last point, where the next document's cursor starts
      cursorContext: null,
      cursorAt: null,
      dialog: null,
      dialogWaiters: [],
      // The request sets of the running outcome watches
      requestWatches: new Set(),
      ready: null,
      humanUntil: 0,
      agentInputUntil: 0,
    });
  }
  return tabStates.get(tabId);
}

function clearTabRefs(state) {
  state.refs.clear();
  state.refClears += 1;
}

/** Forget every snapshot ref, as after the chat's sites change. */
export function clearRefs() {
  for (const state of tabStates.values()) clearTabRefs(state);
}

/** Mark a grant as ended, so its running calls stop. */
export function grantEnded(grantId) {
  endedGrants.add(grantId);
}

export function forgetTab(tabId) {
  tabStates.delete(tabId);
}

export function isHumanControlled(tabId) {
  return (tabStates.get(tabId)?.humanUntil ?? 0) > inputTime();
}

const send = (tabId, method, params = {}) => chrome.debugger.sendCommand({ tabId }, method, params);
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/** Call `attempt` every POLL_MS until it gives a value, and throw `onTimeout()`
 * at the deadline. The first attempt always runs; no retry starts after the
 * deadline. */
async function poll(deadline, attempt, onTimeout) {
  for (;;) {
    const value = await attempt();
    if (value !== undefined) return value;
    if (Date.now() >= deadline) throw onTimeout();
    await sleep(POLL_MS);
    if (Date.now() >= deadline) throw onTimeout();
  }
}

// ---- attachment and events ----

/** Attach the debugger to a tab and turn on what the driver reads. */
export function attach(tabId) {
  const state = stateOf(tabId);
  state.ready ??= (async () => {
    try {
      await chrome.debugger.attach({ tabId }, "1.3");
    } catch (error) {
      // A worker restart keeps the extension's attachment.
      if (!/already attached/i.test(String(error?.message))) throw error;
    }
    // Runtime.enable exposes the binding to WORLD in each new document.
    for (const domain of ["Page", "DOM", "Runtime"]) await send(tabId, `${domain}.enable`);
    // A tab behind another one is hidden and runs no animation frames, so a
    // page that handles a click or Enter in one would do nothing. Focus
    // emulation keeps it visible and rendering while the driver is attached.
    await send(tabId, "Emulation.setFocusEmulationEnabled", { enabled: true });
    await send(tabId, "Runtime.addBinding", { name: HUMAN_BINDING, executionContextName: WORLD });
    await send(tabId, "Page.addScriptToEvaluateOnNewDocument", { source: HUMAN_INPUT_SCRIPT, worldName: WORLD });
    const frames = await frameUrls(tabId);
    state.mainFrameId = frames.keys().next().value ?? null;
    state.mainFrameUrl = frames.get(state.mainFrameId)?.url;
    for (const frameId of frames.keys()) {
      const world = await send(tabId, "Page.createIsolatedWorld", { frameId, worldName: WORLD }).catch(() => null);
      // A frame that navigates meanwhile is gone; its next document gets the script.
      if (world)
        await send(tabId, "Runtime.evaluate", {
          expression: HUMAN_INPUT_SCRIPT,
          contextId: world.executionContextId,
        }).catch(() => {});
    }
  })().catch(async (error) => {
    state.ready = null;
    // A half-set-up attachment goes, so nothing stays attached to the tab.
    await chrome.debugger.detach({ tabId }).catch(() => {});
    throw fail(`Could not control the tab: ${error?.message ?? error}`);
  });
  return state.ready;
}

export async function detach(tabId) {
  // Sent first, so it runs before the detach, but not awaited: the cursor
  // must not hold up the release, and it also removes itself when idle
  void cursorCall(tabId, ["remove", 0, 0], false);
  tabStates.delete(tabId);
  await chrome.debugger.detach({ tabId }).catch(() => {});
}

/** Debugger events of attached tabs. */
export function handleEvent({ tabId }, method, params) {
  const state = tabStates.get(tabId);
  if (!state) return;
  if (method === "Page.javascriptDialogOpening") {
    const message = String(params.message ?? "").slice(0, 2000);
    state.dialog = { type: params.type, message, origin: params.url ?? "" };
    clearTabRefs(state);
    for (const resolve of state.dialogWaiters.splice(0)) resolve();
  } else if (method === "Page.javascriptDialogClosed") {
    state.dialog = null;
  } else if (method === "Page.frameNavigated") {
    // A history move can change a child frame's document only.
    state.commits += 1;
    if (!params.frame?.parentId) {
      state.pageCommits += 1;
      state.mainFrameId = params.frame.id;
      state.mainFrameUrl = params.frame.url;
      if (!state.glowOrigins?.includes(originOf(params.frame.url)))
        state.glowUntil = 0;
      state.cursorContext = null;
      clearTabRefs(state);
    }
  } else if (method === "Page.domContentEventFired" && state.glowUntil > Date.now()) {
    // A click can replace the document between calls. Restore the frame
    // without extending the idle timeout.
    void cursorCall(tabId, ["glow", 0, 0]);
  } else if (method === "Page.navigatedWithinDocument") {
    // A child frame's fragment change is not the page's move.
    if (params.frameId === state.mainFrameId) {
      state.commits += 1;
      state.pageCommits += 1;
    }
  } else if (method === "Network.requestWillBeSent") {
    if (["Fetch", "XHR", "Document"].includes(params.type))
      for (const pending of state.requestWatches) pending.add(params.requestId);
  } else if (method === "Network.loadingFinished" || method === "Network.loadingFailed") {
    for (const pending of state.requestWatches) pending.delete(params.requestId);
  } else if (method === "Runtime.bindingCalled" && params.name === HUMAN_BINDING) {
    const now = inputTime();
    // A busy page can deliver the agent's own input after the margin expires.
    const eventTime = Number(params.payload) || now;
    if (eventTime <= state.agentInputUntil + AGENT_INPUT_MARGIN_MS) return;
    state.humanUntil = now + HUMAN_HOLD_MS;
    clearTabRefs(state);
  }
}

// ---- sites and tabs ----

const LOOPBACK = /^(localhost|127(?:\.\d{1,3}){3}|\[::1\])(?::\d+)?(?:[/?#]|$)/i;

function normalizeUrl(raw) {
  const trimmed = String(raw).trim();
  if (!trimmed) throw invalid("The URL is empty.");
  if (trimmed === "about:blank") return trimmed;
  // "host:port" looks like a scheme but is not one.
  const hasScheme = !/^[^\s:/?#]+:\d+(?:[/?#]|$)/.test(trimmed) && /^[a-z][a-z\d+.-]*:/i.test(trimmed);
  const url = parseUrl(hasScheme ? trimmed : `${LOOPBACK.test(trimmed) ? "http" : "https"}://${trimmed}`);
  if (!url) throw invalid(`Not a valid URL: ${trimmed.slice(0, 200)}`);
  if (url.protocol !== "http:" && url.protocol !== "https:") throw invalid("Only http and https URLs open.");
  return url.href;
}

function parseUrl(url) {
  try {
    return new URL(url);
  } catch {
    return null;
  }
}

export function originOf(url) {
  const parsed = parseUrl(url);
  return parsed?.protocol === "http:" || parsed?.protocol === "https:" ? parsed.origin : null;
}

/** A tab's own page: only a shared site. A blank page at the top may hold the
 * content of the site that opened it. */
export function pageShared(grant, url) {
  return grant.origins.includes(originOf(url));
}

/** A frame's document: a shared site, or a blank or srcdoc document, which
 * takes the origin of the shared page around it. */
export function isShared(grant, url) {
  // Blank and srcdoc documents take the origin of the shared page around them.
  if (url === "about:blank" || url === "about:srcdoc" || url === "") return true;
  return grant.origins.includes(originOf(url));
}

/** Each frame's URL and parent by frame ID, the page's own frame first. */
async function frameUrls(tabId) {
  const frames = new Map();
  const walk = ({ frame, childFrames = [] }) => {
    frames.set(frame.id, { url: frame.url, parentId: frame.parentId ?? null });
    childFrames.forEach(walk);
  };
  walk((await send(tabId, "Page.getFrameTree")).frameTree);
  return frames;
}

/** A frame that the chat may use: a shared site, or a blank or srcdoc
 * document that inherits from a shared one. Its nearest frame above it with a
 * web address decides, not the frames above that one. A frame that Chrome
 * does not list counts as not shared. */
function frameShared(grant, frames, frameId) {
  const frame = frames.get(frameId);
  if (!frame || !isShared(grant, frame.url)) return false;
  return originOf(frame.url) !== null || frame.parentId === null || frameShared(grant, frames, frame.parentId);
}

async function tabJson(grant, tabId) {
  const tab = await chrome.tabs.get(tabId);
  const { dialog } = stateOf(tabId);
  const shared = pageShared(grant, tab.url ?? "");
  const blank = !tab.url || tab.url === "about:blank";
  return {
    id: String(tab.id),
    url: shared ? (tab.url ?? "") : blank ? "about:blank" : "(a site that this chat may not use)",
    title: shared ? (tab.title ?? "") : "",
    loading: tab.status === "loading",
    controller: isHumanControlled(tabId) ? "human" : "agent",
    // Only a dialog whose own site is shared shows; a blank frame's dialog
    // may belong to an unshared parent.
    dialog: shared && dialog && grant.origins.includes(originOf(dialog.origin)) ? dialog : null,
  };
}

function resolveTab(grant, params) {
  if (params.tab == null) {
    if (grant.current == null)
      throw new OperationError("tab_not_found", "This chat has no open tab. Open one with browser_open.");
    return grant.current;
  }
  const tabId = Number(params.tab);
  if (grant.tabs.includes(tabId)) return tabId;
  throw new OperationError(
    "tab_not_found",
    `Tab ${String(params.tab).slice(0, 50)} is not one of this chat's tabs. Read browser_status.`
  );
}

/** The tab, if the grant runs and the tab is on a shared site. `leaving` is
 * for a move to an allowed URL: it reads nothing of the page that the tab is
 * on, so that page's site may be any. */
async function checkTab(grant, tabId, leaving = false) {
  if (endedGrants.has(grant.id) || grant.expires_at * 1000 <= Date.now()) throw grantEndedError();
  const tab = await chrome.tabs.get(tabId).catch(() => null);
  if (!tab) throw new OperationError("tab_not_found", "The tab closed.");
  // The tab's own site may be private: the refusal does not name it.
  if (!leaving && !pageShared(grant, tab.url ?? ""))
    throw fail(
      "The tab is on a site that this chat may not use yet. " +
        "Open the page URL with browser_open, so Onyx asks the user to allow the site."
    );
  return tab;
}

/** The tab, checked and attached; with `writable`, also free of a dialog and
 * of the user's control. */
async function sharedTab(grant, tabId, { leaving = false, writable = false } = {}) {
  const tab = await checkTab(grant, tabId, leaving);
  await attach(tabId);
  if (writable && stateOf(tabId).dialog) throw dialogPending();
  if (writable && isHumanControlled(tabId)) throw humanControlError(tabId);
  return tab;
}

/** Stop a write when its call ran past its deadline (the server already
 * gave up on it), its grant ended, the user took the tab, or the tab left
 * the shared sites meanwhile. */
async function checkLive({ grant, tabId, deadline, leaving }) {
  if (Date.now() > deadline)
    throw new OperationError(
      "timeout",
      "The call ran out of time before Chrome could act. Check the page before you retry."
    );
  if (endedGrants.has(grant.id) || grant.expires_at * 1000 <= Date.now()) throw grantEndedError();
  if (isHumanControlled(tabId)) throw humanControlError(tabId);
  await checkTab(grant, tabId, leaving);
  // The lookup takes time: the call may have run out, or the grant or the
  // tab's control may have changed.
  if (Date.now() > deadline)
    throw new OperationError(
      "timeout",
      "The call ran out of time before Chrome could act. Check the page before you retry."
    );
  if (endedGrants.has(grant.id)) throw grantEndedError();
  if (isHumanControlled(tabId)) throw humanControlError(tabId);
}

// ---- frames and fields ----

/** DOM.describeNode of a node, or null when Chrome cannot describe it. */
const describe = (tabId, node) =>
  send(tabId, "DOM.describeNode", { ...node, depth: 1 }).then(({ node: found }) => found, () => null);

function isPassword(node) {
  const attributes = node?.attributes ?? [];
  for (let i = 0; i < attributes.length; i += 2) {
    if (attributes[i] === "type" && String(attributes[i + 1]).toLowerCase() === "password") return true;
  }
  return false;
}

const isFrameOwner = (node) => node.nodeName === "IFRAME" || node.nodeName === "FRAME";

/** The frame that an iframe element holds; null for another element, and
 * undefined when Chrome cannot tell. */
async function iframeFrameId(tabId, backendNodeId) {
  const node = await describe(tabId, { backendNodeId });
  if (!node) return undefined;
  return isFrameOwner(node) ? (node.contentDocument?.frameId ?? node.frameId ?? undefined) : null;
}

/** Refuse input at a point whose frame is not shared: the frame of the
 * element there, and the frame that an iframe element there holds. */
async function checkPoint(grant, tabId, { x, y }) {
  // Like input, the hit test passes through pointer-events: none, so a
  // layer of such elements cannot hide a frame from the check.
  // The hit test takes page coordinates, which include the scroll offset.
  const metrics = await send(tabId, "Page.getLayoutMetrics").catch(() => null);
  const view = metrics?.cssLayoutViewport;
  const answer = view
    ? await send(tabId, "DOM.getNodeForLocation", {
        x: Math.round(x + view.pageX),
        y: Math.round(y + view.pageY),
      }).catch(() => null)
    : null;
  if (!answer) throw fail("Chrome could not tell what is at that point. Scroll it into view and retry.");
  const frames = await frameUrls(tabId);
  const inner = await iframeFrameId(tabId, answer.backendNodeId);
  // An element that Chrome cannot place in a frame takes no input.
  if (inner === undefined) throw outsideFrame();
  for (const frameId of [answer.frameId, inner]) {
    if (frameId && !frameShared(grant, frames, frameId)) throw outsideFrame();
  }
}

/** Refuse keys when focus is in a password field or in a frame that is not
 * shared. A focused frame of another shared site is checked inside, through
 * an isolated world (`contextId`). */
async function checkFocus(grant, tabId, contextId) {
  const unchecked = fail("Onyx cannot check the focused field, so it does not press keys there.");
  const where = contextId === undefined ? {} : { contextId };
  const answer = await send(tabId, "Runtime.evaluate", { expression: ACTIVE_ELEMENT, ...where }).catch(() => null);
  if (!answer || answer.exceptionDetails) throw unchecked;
  if (!answer.result.objectId) return;
  const node = await describe(tabId, { objectId: answer.result.objectId });
  if (!node) throw unchecked;
  if (node.nodeName === "INPUT" && isPassword(node)) throw passwordRefused();
  if (!isFrameOwner(node)) return;
  const frameId = node.contentDocument?.frameId ?? node.frameId;
  if (!frameShared(grant, await frameUrls(tabId), frameId)) throw outsideFrame();
  const world = await send(tabId, "Page.createIsolatedWorld", { frameId, worldName: WORLD }).catch(() => null);
  if (!world) throw unchecked;
  await checkFocus(grant, tabId, world.executionContextId);
}

// ---- snapshot ----

const PASS_THROUGH_ROLES = new Set(["generic", "none", "GenericContainer", "WebArea"]);
const VALUE_ROLES = new Set(["textbox", "searchbox", "combobox", "spinbutton", "slider"]);
const STATE_PROPERTIES = ["checked", "disabled", "expanded", "level", "selected", "pressed", "focused", "required"];

const quote = (text) => `"${String(text).replace(/\s+/g, " ").trim().replace(/"/g, '\\"').slice(0, 300)}"`;

const axTree = (tabId, frameId) =>
  send(tabId, "Accessibility.getFullAXTree", frameId ? { frameId } : {}).then(({ nodes }) => nodes);

/** The page's accessibility tree as text, and the refs of its elements, which
 * act calls use until the next snapshot or navigation. */
async function snapshotText(grant, tab) {
  const tabId = tab.id;
  const frames = await frameUrls(tabId);
  refGeneration += 1;
  const generation = refGeneration.toString(36);
  const refs = new Map();
  let refCount = 0;
  const lines = [`Title: ${tab.title ?? ""}`, `URL: ${tab.url ?? ""}`, ""];
  let length = lines.join("\n").length;
  let full = false;
  const push = (line) => {
    if (full) return;
    length += line.length + 1;
    full = length > MAX_SNAPSHOT_CHARS;
    lines.push(full ? "- (the snapshot stops here: the page is longer)" : line);
  };

  // `frameId` is the frame of the nodes; null for the page's own tree.
  const renderTree = async (nodes, level, frameDepth, frameId = null) => {
    const byId = new Map(nodes.map((node) => [node.nodeId, node]));
    const render = async (node, level) => {
      const role = node.role?.value ?? "";
      const name = (node.name?.value ?? "").trim() ? node.name.value : "";
      const indent = "  ".repeat(level);
      const children = (node.childIds ?? []).map((id) => byId.get(id)).filter(Boolean);
      if (full || role === "LineBreak") return;
      if (role === "StaticText") {
        if (name) push(`${indent}- text: ${quote(name)}`);
        return;
      }
      if (node.ignored || role === "RootWebArea" || (PASS_THROUGH_ROLES.has(role) && !name)) {
        for (const child of children) await render(child, level);
        return;
      }
      let line = `${indent}- ${role === "Iframe" ? "iframe" : role}${name && ` ${quote(name)}`}`;
      for (const property of node.properties ?? []) {
        const value = property.value?.value;
        if (!STATE_PROPERTIES.includes(property.name) || [false, undefined, "false"].includes(value)) continue;
        line += value === true || value === "true" ? ` [${property.name}]` : ` [${property.name}=${value}]`;
      }
      const backendNodeId = node.backendDOMNodeId;
      if (backendNodeId !== undefined) {
        refCount += 1;
        const ref = `e${generation}_${refCount}`;
        refs.set(ref, { backendNodeId, frameId });
        line += ` [ref=${ref}]`;
      }
      const value = node.value?.value;
      if (VALUE_ROLES.has(role) && value !== undefined && value !== "") {
        const masked = backendNodeId !== undefined && isPassword(await describe(tabId, { backendNodeId }));
        line += `: ${masked ? "••••••" : quote(value)}`;
      }
      if (role === "Iframe" && backendNodeId !== undefined && frameDepth < 3) {
        push(`${line}:`);
        // A frame of a site that the user did not share, or that changed
        // sites during the read, stays unread.
        const childFrameId = await iframeFrameId(tabId, backendNodeId);
        let frameNodes = null;
        if (childFrameId && frameShared(grant, frames, childFrameId))
          frameNodes = await axTree(tabId, childFrameId).catch(() => null);
        if (frameNodes && !frameShared(grant, await frameUrls(tabId), childFrameId)) frameNodes = null;
        if (frameNodes?.length) await renderTree(frameNodes, level + 1, frameDepth + 1, childFrameId);
        else push(`${indent}  - text: "(this frame cannot be read)"`);
        return;
      }
      push(children.length ? `${line}:` : line);
      for (const child of children) await render(child, level + 1);
    };
    const root = nodes.find((node) => !node.parentId) ?? nodes[0];
    if (root) await render(root, level);
  };

  await renderTree(await axTree(tabId, null), 0, 0);
  return { text: lines.join("\n"), refs };
}

// ---- elements and input ----

/** The element of a snapshot ref or a CSS selector. A selector waits for a
 * match until the deadline. */
async function resolveTarget(grant, tabId, { ref, selector }, deadline) {
  if (ref !== undefined) {
    const key = String(ref).trim().replace(/^\[?(?:aria-)?ref=/, "").replace(/\]$/, "");
    const entry = stateOf(tabId).refs.get(key);
    // An element of a frame whose site the chat may no longer use stays untouched.
    if (entry?.frameId && !frameShared(grant, await frameUrls(tabId), entry.frameId)) throw outsideFrame();
    const answer =
      entry === undefined
        ? null
        : await send(tabId, "DOM.resolveNode", { backendNodeId: entry.backendNodeId }).catch(() => null);
    if (answer) return answer.object.objectId;
    throw staleRef();
  }
  if (selector === undefined) throw invalid("Pass ref or selector.");
  const shown = String(selector).slice(0, 200);
  const expression = `document.querySelector(${JSON.stringify(selector)})`;
  return poll(
    deadline,
    async () => {
      // A grant that ended meanwhile ends the lookup at once.
      if (endedGrants.has(grant.id) || grant.expires_at * 1000 <= Date.now()) throw grantEndedError();
      // A page between documents has no context to probe: try again. A
      // closed tab ends the lookup at once.
      const answer = await send(tabId, "Runtime.evaluate", { expression }).catch(() => null);
      if (!answer) {
        if (!(await chrome.tabs.get(tabId).catch(() => null))) throw fail("The tab closed.");
        return undefined;
      }
      const { result, exceptionDetails } = answer;
      if (exceptionDetails) throw invalid(`Bad selector: ${shown}`);
      return result.objectId;
    },
    () => new OperationError("timeout", `No element matches ${shown}.`)
  );
}

/** Run `fn` in the page with `this` as the element; returns its value. */
async function callOn(tabId, objectId, fn, args = []) {
  const { result, exceptionDetails } = await send(tabId, "Runtime.callFunctionOn", {
    objectId,
    functionDeclaration: fn.toString(),
    arguments: args.map((value) => ({ value })),
    returnByValue: true,
    awaitPromise: true,
  });
  if (exceptionDetails)
    throw fail(exceptionDetails.exception?.description?.split("\n")[0] ?? "The page refused the action.");
  return result.value;
}

/** The element's center, once it is visible and not covered. */
async function actionPoint(ctx, objectId, { scroll = true } = {}) {
  const { tabId } = ctx;
  let reason = "is not visible";
  const hitTest = function (x, y) {
    const view = this.ownerDocument.defaultView;
    if (view !== view.top) return true;
    // Look through open shadow roots to the element that takes the point.
    let found = this.ownerDocument.elementFromPoint(x, y);
    while (found?.shadowRoot) {
      const inner = found.shadowRoot.elementFromPoint(x, y);
      if (!inner || inner === found) break;
      found = inner;
    }
    return !!found && (found === this || this.contains(found));
  };
  return poll(
    ctx.deadline,
    async () => {
      await checkLive(ctx);
      if (scroll) await send(tabId, "DOM.scrollIntoViewIfNeeded", { objectId }).catch(() => {});
      const { quads: [quad] = [] } = await send(tabId, "DOM.getContentQuads", { objectId }).catch(() => ({}));
      if (!quad) return undefined;
      const x = (quad[0] + quad[2] + quad[4] + quad[6]) / 4;
      const y = (quad[1] + quad[3] + quad[5] + quad[7]) / 4;
      // A hit test that fails counts as covered: no click at an unchecked point.
      if (await callOn(tabId, objectId, hitTest, [x, y]).catch(() => false)) return { x, y };
      reason = "is covered by another element";
      return undefined;
    },
    () => new OperationError("timeout", `The element ${reason}. Close what covers it, or scroll, then retry.`)
  );
}

/** Send input. A page dialog blocks input events until it closes, so the
 * send also ends when a dialog opens; the event finishes after the answer. */
async function input(ctx, method, params) {
  await checkLive(ctx);
  const state = stateOf(ctx.tabId);
  state.agentInputUntil = inputTime() + 1_000;
  const sent = send(ctx.tabId, method, params);
  sent.catch(() => {});
  let waiter;
  const dialogOpened = state.dialog
    ? Promise.resolve()
    : new Promise((resolve) => state.dialogWaiters.push((waiter = resolve)));
  try {
    await Promise.race([sent, dialogOpened]);
  } finally {
    state.dialogWaiters = state.dialogWaiters.filter((resolve) => resolve !== waiter);
    state.agentInputUntil = inputTime();
  }
}

const mouse = (ctx, type, { x, y }, extra = {}) => input(ctx, "Input.dispatchMouseEvent", { type, x, y, ...extra });

// ---- the agent's cursor ----

const CURSOR_MIN_GLIDE_MS = 250;
const CURSOR_MAX_GLIDE_MS = 650;
// A visible scroll goes out in steps of about this size, this far apart.
const SCROLL_STEP_PX = 40;
const SCROLL_MAX_STEPS = 16;
const SCROLL_STEP_MS = 24;
const CURSOR_ACTIVE_MS = 700;
// Without actions for this long, the cursor hides.
const CURSOR_IDLE_MS = 30_000;
// The glow stays this long after the agent's last call: a model can think
// for a minute between two steps.
const GLOW_IDLE_MS = 120_000;
// The driver refreshes the glow this often while it stays.
const GLOW_REFRESH_MS = 5_000;
// Without a refresh for this long, the glow and the cursor remove
// themselves. That also covers a detach without the driver (Chrome's
// Cancel) and a worker restart that loses the tab's state.
const GLOW_TTL_MS = 15_000;
// A cursor call waits no longer than this: a dialog or a busy page blocks
// page scripts, and the cursor must never hold up input or a detach.
const CURSOR_CALL_MS = 1_000;
// Time that a call keeps for its input: the cursor does not use it.
const CURSOR_INPUT_RESERVE_MS = 500;
const CURSOR_WORLD = "onyx-cursor";

// Draws the agent's cursor in the page's top document, in a closed shadow
// root that the page's styles do not reach. It takes no pointer input, so
// hit tests and input pass through it, and it is aria-hidden, so snapshots
// leave it out. "remove" only acts on an existing cursor.
const CURSOR_SCRIPT = `function (phase, x, y, fromX, fromY) {
  let cursor = globalThis.__onyxCursor;
  const alive = !!cursor && cursor.host.isConnected;
  const remove = () => {
    clearTimeout(cursor.timer);
    clearTimeout(cursor.hide);
    clearTimeout(cursor.idle);
    cursor.host.remove();
    cursor.frame.remove();
    delete globalThis.__onyxCursor;
  };
  if (phase === "remove") {
    if (alive) remove();
    return alive;
  }
  if (!alive) {
    // Only cursors that the driver made: a page may use the same tag name
    for (const old of document.querySelectorAll(
      "onyx-agent-cursor[data-onyx-driver], onyx-agent-frame[data-onyx-driver]"
    ))
      old.remove();
    // A glow around the page while the agent works in it. Its own top layer
    // element: inside the cursor's moving host it would move too.
    const frame = document.createElement("onyx-agent-frame");
    frame.setAttribute("data-onyx-driver", "");
    frame.setAttribute("aria-hidden", "true");
    frame.setAttribute("popover", "manual");
    frame.style.cssText =
      "all: initial; position: fixed; inset: 0; width: 100vw; height: 100vh; " +
      "z-index: 2147483646; pointer-events: none; opacity: 0; " +
      "transition: opacity 300ms ease-out;";
    const glow = document.createElement("div");
    glow.style.cssText = "position: absolute; inset: 0; pointer-events: none;";
    frame.attachShadow({ mode: "closed" }).append(glow);
    if (!matchMedia("(prefers-reduced-motion: reduce)").matches)
      glow.animate([{ opacity: 0.7 }, { opacity: 1 }], {
        duration: 1600,
        iterations: Infinity,
        direction: "alternate",
        easing: "ease-in-out",
      });
    const host = document.createElement("onyx-agent-cursor");
    host.setAttribute("data-onyx-driver", "");
    host.setAttribute("aria-hidden", "true");
    host.style.cssText =
      "all: initial; position: fixed; left: 0; top: 0; width: 0; height: 0; " +
      "z-index: 2147483647; pointer-events: none; opacity: 0;";
    // A manual popover joins the top layer, above modal dialogs and popovers.
    host.setAttribute("popover", "manual");
    const root = host.attachShadow({ mode: "closed" });
    const ring = document.createElement("div");
    ring.style.cssText =
      "position: absolute; left: -13.5px; top: -13.5px; width: 27px; height: 27px; " +
      "box-sizing: border-box; border-radius: 50%; border: 2px solid; opacity: 0;";
    const svgNs = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(svgNs, "svg");
    svg.setAttribute("width", "36");
    svg.setAttribute("height", "36");
    svg.setAttribute("viewBox", "0 0 24 24");
    // The arrow's tip (4, 3 in the view box, 1.5 px a unit) is at the point.
    svg.style.cssText =
      "position: absolute; left: -6px; top: -4.5px; overflow: visible; " +
      "filter: drop-shadow(0 2px 3px rgba(0, 0, 0, 0.28));";
    const path = document.createElementNS(svgNs, "path");
    path.setAttribute(
      "d",
      "M4 3L19.2 9.6C20.1 10 20 11.3 19.1 11.6L13.2 13.5L11.2 19.4C10.9 20.3 9.6 20.4 9.2 19.5L4 3Z"
    );
    path.setAttribute("stroke-width", "1.2");
    path.setAttribute("stroke-linejoin", "round");
    svg.append(path);
    // The Onyx mark on a small chip below the arrow's right side, clear of it.
    const badge = document.createElement("div");
    badge.style.cssText =
      "position: absolute; left: 19px; top: 21px; width: 15px; height: 15px; " +
      "box-sizing: border-box; border-radius: 4px; display: flex; " +
      "align-items: center; justify-content: center; box-shadow: 0 1px 3px rgba(0, 0, 0, 0.25);";
    const mark = document.createElementNS(svgNs, "svg");
    mark.setAttribute("width", "11");
    mark.setAttribute("height", "11");
    mark.setAttribute("viewBox", "0 0 16 16");
    for (const d of [
      "M8 4L4.5 2.5L8 1L11.5 2.5L8 4Z",
      "M8 12L11.5 13.5L8 15L4.5 13.5L8 12Z",
      "M4 8L2.5 11.5L1 8L2.5 4.5L4 8Z",
      "M12 8L13.5 4.5L15 8L13.5 11.5L12 8Z",
    ]) {
      const part = document.createElementNS(svgNs, "path");
      part.setAttribute("d", d);
      mark.append(part);
    }
    badge.append(mark);
    root.append(ring, svg, badge);
    document.documentElement.append(frame, host);
    cursor = globalThis.__onyxCursor = {
      host,
      frame,
      glow,
      ring,
      path,
      badge,
      mark,
      placed: false,
      timer: 0,
      idle: 0,
    };
  }
  const { host, frame, glow, ring, path, badge, mark } = cursor;
  // Shown again, it is the newest top layer element, above any opened since.
  try {
    if (host.matches(":popover-open")) host.hidePopover();
    // The glow under the cursor
    if (frame.matches(":popover-open")) frame.hidePopover();
    frame.showPopover();
    host.showPopover();
  } catch {}
  // Onyx's primary color: dark gray on a light page, light gray on a dark one.
  const dark = (() => {
    // A canvas pixel turns any CSS color form into 0 to 255 sRGB values.
    cursor.probe ??= document.createElement("canvas").getContext("2d", { willReadFrequently: true });
    // The browser's own background, then the root's and the body's on top:
    // a translucent color shows what is under it.
    let shown = matchMedia("(prefers-color-scheme: dark)").matches ? [18, 18, 18] : [255, 255, 255];
    for (const element of [document.documentElement, document.body]) {
      if (!element || !cursor.probe) continue;
      cursor.probe.clearRect(0, 0, 1, 1);
      cursor.probe.fillStyle = getComputedStyle(element).backgroundColor;
      cursor.probe.fillRect(0, 0, 1, 1);
      const [red, green, blue, alpha] = cursor.probe.getImageData(0, 0, 1, 1).data;
      const cover = alpha / 255;
      shown = [red, green, blue].map((value, index) => value * cover + shown[index] * (1 - cover));
    }
    return 0.2126 * shown[0] + 0.7152 * shown[1] + 0.0722 * shown[2] < 128;
  })();
  const fill = dark ? "#e9e9e9" : "#1c1c1c";
  const edge = dark ? "#1c1c1c" : "#ffffff";
  path.setAttribute("fill", fill);
  path.setAttribute("stroke", edge);
  badge.style.background = fill;
  // Onyx's theme blue (theme-blue-05): blue-50 on a light page, blue-45 on a dark one
  const tint = dark ? "57, 123, 255" : "40, 109, 248";
  glow.style.boxShadow =
    "inset 0 0 0 2px rgba(" + tint + ", 0.85), inset 0 0 20px 3px rgba(" + tint + ", 0.4), " +
    "inset 0 0 140px 32px rgba(" + tint + ", 0.22)";
  frame.style.opacity = "1";
  clearTimeout(cursor.idle);
  cursor.idle = setTimeout(remove, ${GLOW_TTL_MS});
  // "glow" shows the frame only: the agent works in the page without the pointer
  if (phase === "glow") return { visible: document.visibilityState === "visible" };
  mark.setAttribute("fill", edge);
  ring.style.borderColor = fill;
  const still = matchMedia("(prefers-reduced-motion: reduce)").matches;
  // A new document's cursor starts where the last page left it.
  if (!cursor.placed && typeof fromX === "number" && typeof fromY === "number") {
    host.style.transition = "none";
    host.style.transform = "translate(" + fromX + "px, " + fromY + "px)";
    cursor.at = { x: fromX, y: fromY };
    host.getBoundingClientRect();
    cursor.placed = true;
  }
  const from = cursor.at ?? { x, y };
  const distance = Math.hypot(x - from.x, y - from.y);
  const glides = cursor.placed && !still && phase === "move" && distance > 1;
  // Longer moves take longer, within ${CURSOR_MIN_GLIDE_MS} to ${CURSOR_MAX_GLIDE_MS} ms.
  const glideMs = glides
    ? Math.round(Math.min(${CURSOR_MAX_GLIDE_MS}, ${CURSOR_MIN_GLIDE_MS} + distance * 0.6))
    : 0;
  host.style.transition = glides
    ? "opacity 150ms ease-out, transform " + glideMs + "ms cubic-bezier(0.45, 0, 0.2, 1)"
    : "opacity 150ms ease-out";
  host.style.transform = "translate(" + x + "px, " + y + "px)";
  cursor.at = { x, y };
  host.style.opacity = "1";
  cursor.placed = true;
  clearTimeout(cursor.timer);
  cursor.timer = setTimeout(() => (host.style.opacity = "0.6"), ${CURSOR_ACTIVE_MS});
  clearTimeout(cursor.hide);
  cursor.hide = setTimeout(() => {
    host.style.opacity = "0";
    // The next action shows the cursor at its point, without a glide.
    cursor.placed = false;
  }, ${CURSOR_IDLE_MS});
  if (phase === "click" && !still) {
    ring.animate(
      [{ opacity: 0.6, transform: "scale(0.6)" }, { opacity: 0, transform: "scale(1.8)" }],
      { duration: 600, easing: "cubic-bezier(0, 0, 0.2, 1)" }
    );
    path.style.transformOrigin = "4px 3px";
    path.animate(
      [{ transform: "scale(1)" }, { transform: "scale(0.85)" }, { transform: "scale(1)" }],
      { duration: 220, easing: "ease-out" }
    );
  }
  return { visible: document.visibilityState === "visible" };
}`;

/** Run the cursor script in its own world of the tab's top document, for
 * at most CURSOR_CALL_MS. A navigation ends the world; `create` makes a new
 * one. Best effort: a page that refuses it only loses the cursor. */
function cursorCall(tabId, args, create = true, limitMs = CURSOR_CALL_MS) {
  if (limitMs <= 0) return Promise.resolve(false);
  const late = sleep(Math.min(limitMs, CURSOR_CALL_MS)).then(() => false);
  return Promise.race([runCursor(tabId, args, create).catch(() => false), late]);
}

async function runCursor(tabId, args, create) {
  const state = tabStates.get(tabId);
  if (!state?.mainFrameId) return false;
  for (let attempt = 0; attempt < 2; attempt += 1) {
    if (state.cursorContext == null) {
      if (!create) return false;
      const world = await send(tabId, "Page.createIsolatedWorld", {
        frameId: state.mainFrameId,
        worldName: CURSOR_WORLD,
      }).catch(() => null);
      if (!world) return false;
      state.cursorContext = world.executionContextId;
    }
    try {
      const { result } = await send(tabId, "Runtime.callFunctionOn", {
        functionDeclaration: CURSOR_SCRIPT,
        executionContextId: state.cursorContext,
        arguments: args.map((value) => ({ value })),
        returnByValue: true,
      });
      return result?.value ?? false;
    } catch {
      state.cursorContext = null;
    }
  }
  return false;
}

/** The point to act at after the cursor's wait, checked again: the page
 * can move the target, replace it, or move a frame under the point
 * meanwhile. A target that left the page is found again by its selector; a
 * ref to it is stale. `target` is null for a point without an element.
 * `follow` moves the cursor to a new point. */
async function settle(ctx, target, point, { follow = true } = {}) {
  if (target) {
    const connected = await callOn(ctx.tabId, target.objectId, isConnected).catch(() => false);
    if (!connected) {
      if (target.selector === undefined) throw staleRef();
      target.objectId = await resolveTarget(ctx.grant, ctx.tabId, { selector: target.selector }, ctx.deadline);
    }
    const next = await actionPoint(ctx, target.objectId, { scroll: false });
    // The input uses the new point; only a visible move redraws the cursor.
    if (follow && (Math.abs(next.x - point.x) >= 1 || Math.abs(next.y - point.y) >= 1))
      // The last measure: the input does not wait for the cursor
      void showCursor(ctx, next, "move", { glide: false });
    point = next;
  }
  await checkPoint(ctx.grant, ctx.tabId, point);
  return point;
}

function isConnected() {
  return this.isConnected;
}

/** Glow around the page while the agent works in the tab, kept for
 * GLOW_IDLE_MS after the last call. Not awaited: the call never waits for it. */
function glowTab(grant, tabId) {
  const state = tabStates.get(tabId);
  if (!state || !pageShared(grant, state.mainFrameUrl ?? "")) return;
  state.glowOrigins = grant.origins;
  state.glowUntil = Date.now() + GLOW_IDLE_MS;
  void cursorCall(tabId, ["glow", 0, 0]);
  glowRefresh ||= setInterval(refreshGlows, GLOW_REFRESH_MS);
}

let glowRefresh = 0;

/** Keeps each glow alive, and shows it again on a page that loaded since. A
 * tab that the driver let go has no state, so its glow times out. */
function refreshGlows() {
  let active = false;
  for (const [tabId, state] of tabStates) {
    if (!(state.glowUntil > Date.now())) continue;
    active = true;
    void cursorCall(tabId, ["glow", 0, 0]);
  }
  if (!active) {
    clearInterval(glowRefresh);
    glowRefresh = 0;
  }
}

/** Show the cursor without waiting for animation. Return whether the tab is visible. */
async function showCursor(ctx, point, phase, { glide: wantGlide = true } = {}) {
  const state = stateOf(ctx.tabId);
  // Focus emulation makes a tab behind another one report itself visible:
  // only the active tab gets the glide.
  const front = (await chrome.tabs.get(ctx.tabId).catch(() => null))?.active === true;
  const glide = wantGlide && front;
  const from = state.cursorAt;
  state.cursorAt = point;
  // The input keeps its share of the call's time.
  const limit = ctx.deadline - Date.now() - CURSOR_INPUT_RESERVE_MS;
  const shown = await cursorCall(
    ctx.tabId,
    [glide ? phase : "jump", point.x, point.y, from?.x ?? null, from?.y ?? null],
    true,
    limit
  );
  if (typeof shown !== "object" || !shown) return false;
  return front && shown.visible === true;
}

const KEY_CODES = {
  Tab: 9, Escape: 27, Backspace: 8, Delete: 46, Home: 36, End: 35, PageUp: 33, PageDown: 34,
  ArrowUp: 38, ArrowDown: 40, ArrowLeft: 37, ArrowRight: 39,
};
const MODIFIER_BITS = { Alt: 1, Control: 2, Meta: 4, Shift: 8 };

function keyDefinition(key) {
  if (key === "Space" || key === " ") return { key: " ", code: "Space", keyCode: 32, text: " " };
  if (key === "Enter") return { key, code: key, keyCode: 13, text: "\r" };
  if (Object.hasOwn(KEY_CODES, key)) return { key, code: key, keyCode: KEY_CODES[key] };
  if (/^F([1-9]|1[0-2])$/.test(key)) return { key, code: key, keyCode: 111 + Number(key.slice(1)) };
  if ([...key].length !== 1) throw invalid(`Unknown key ${key.slice(0, 50)}.`);
  const upper = key.toUpperCase();
  const code = /[a-z]/i.test(key) ? `Key${upper}` : /\d/.test(key) ? `Digit${key}` : "";
  return { key, code, keyCode: upper.charCodeAt(0), text: key };
}

async function pressKey(ctx, key, modifiers = []) {
  const { code, keyCode, text: keyText, key: name } = keyDefinition(key);
  const bits = modifiers.reduce((sum, modifier) => sum | (MODIFIER_BITS[modifier] ?? 0), 0);
  // Control, Meta and Alt chords type no text.
  const text = bits & ~MODIFIER_BITS.Shift ? undefined : keyText;
  const base = { key: name, code, windowsVirtualKeyCode: keyCode, nativeVirtualKeyCode: keyCode, modifiers: bits };
  const down = text ? { type: "keyDown", text, unmodifiedText: text } : { type: "rawKeyDown" };
  await input(ctx, "Input.dispatchKeyEvent", { ...base, ...down });
  await input(ctx, "Input.dispatchKeyEvent", { ...base, type: "keyUp" });
}

// ---- navigation ----

async function waitForReady(tabId, readiness, deadline) {
  const late = () =>
    new OperationError(
      "timeout",
      "The page did not finish loading in time. Check it with browser_status or browser_snapshot before you retry."
    );
  // No first probe after the deadline: a page that loads late is a timeout.
  if (Date.now() >= deadline) throw late();
  await poll(
    deadline,
    async () => {
      const answer = await send(tabId, "Runtime.evaluate", { expression: "document.readyState" }).catch(() => null);
      const ready = answer?.result?.value;
      if (ready === "complete" || (readiness === "domcontentloaded" && ready === "interactive")) return true;
      return stateOf(tabId).dialog ? true : undefined;
    },
    late
  );
}

async function navigateTab(grant, tabId, target, readiness, deadline) {
  // A move to an allowed URL, or back or forward to an allowed entry, may
  // leave any page; a reload may not.
  const leaving = target.url !== undefined || target.history !== "reload";
  await checkLive({ grant, tabId, deadline, leaving });
  if (target.url !== undefined) {
    if (!isShared(grant, target.url)) throw fail(outsideMessage(target.url));
    const { errorText } = await send(tabId, "Page.navigate", { url: target.url });
    if (errorText) throw fail(`Navigation to ${target.url} failed: ${errorText}`);
  } else if (target.history === "reload") {
    await send(tabId, "Page.reload");
  } else {
    const { currentIndex, entries } = await send(tabId, "Page.getNavigationHistory");
    const entry = entries[currentIndex + (target.history === "back" ? -1 : 1)];
    if (!entry) throw fail(`There is no page to go ${target.history} to.`);
    if (!isShared(grant, entry.url)) throw fail("That page is on a site that this chat may not use yet.");
    await checkLive({ grant, tabId, deadline, leaving });
    const state = stateOf(tabId);
    const page = state.pageCommits;
    await send(tabId, "Page.navigateToHistoryEntry", { entryId: entry.id });
    // The old page is still "complete" until the move commits, and then its
    // entry is current. Chrome reports a pending entry as current, so the
    // move also needs a top-level commit (a redirect lands on another URL), or
    // the page on the entry's URL (a child frame's move commits no page).
    const moved = async () => {
      const history = await send(tabId, "Page.getNavigationHistory").catch(() => null);
      if (history?.entries[history.currentIndex]?.id !== entry.id) return false;
      if (state.pageCommits !== page) return true;
      const answer = await send(tabId, "Runtime.evaluate", { expression: "location.href", returnByValue: true }).catch(
        () => null
      );
      return answer?.result?.value === entry.url;
    };
    await poll(
      deadline,
      async () => (state.dialog || (await moved()) ? true : undefined),
      () => new OperationError("timeout", `The ${target.history} move did not finish in time.`)
    );
    // A page restored from the back-forward cache stays "interactive" with
    // the debugger attached, so a history move waits for its parsed page.
    readiness = "domcontentloaded";
  }
  // A call past its deadline leaves the refs of a newer snapshot alone
  if (Date.now() <= deadline) clearTabRefs(stateOf(tabId));
  await sleep(POLL_MS);
  await waitForReady(tabId, readiness, deadline);
}

// Keep page text inside the isolated world. A navigation destroys the handle.
const WATCH_CHANGE = `(() => {
  const read = () => (document.body?.innerText ?? "").slice(0, 20000);
  const before = read();
  return (budget) => new Promise(resolve => {
    const changed = () => {
      const text = read();
      if (text === before || document.querySelector('[aria-busy="true"], progress:not([value])')) return false;
      return !text.split("\\n").some(line => /^(loading|processing|saving|please wait)[.… ]*$/i.test(line.trim()));
    };
    if (changed()) return resolve();
    const observer = new MutationObserver(() => { if (changed()) finish(); });
    const finish = () => { observer.disconnect(); clearTimeout(timer); resolve(); };
    const timer = setTimeout(finish, budget);
    observer.observe(document, { subtree: true, childList: true, characterData: true,
      attributes: true, attributeFilter: ["aria-busy", "hidden", "open"] });
  });
})()`;

async function startWatch(tabId) {
  const frameId = stateOf(tabId).mainFrameId;
  if (!frameId) return;
  const world = await send(tabId, "Page.createIsolatedWorld", { frameId, worldName: WORLD });
  const { result } = await send(tabId, "Runtime.evaluate", { expression: WATCH_CHANGE, contextId: world.executionContextId });
  return result.objectId;
}

async function watchChange(tabId, deadline) {
  const setup = startWatch(tabId).catch(() => null);
  const handle = await Promise.race([setup, sleep(Math.min(100, (deadline - Date.now()) / 4))]);
  if (!handle) void setup.then((objectId) => {
    if (objectId) void send(tabId, "Runtime.releaseObject", { objectId }).catch(() => null);
  });
  return handle;
}

// Keep DOM identity and text in the isolated world. Only a settled yes/no
// crosses CDP. Capture the actual control before the site's handler removes it.
const WATCH_OUTCOME = `(navigated => {
  const visible = el => el.checkVisibility({ visibilityProperty: true }) && el.getClientRects().length;
  const alerts = () => [...document.querySelectorAll('[role=alert], [role=alertdialog], [aria-live=assertive]')]
    .filter(visible).filter(el => el.innerText?.trim());
  const invalid = () => [...document.querySelectorAll('[aria-invalid=true], :user-invalid')].filter(visible);
  const originalAlerts = new Map(alerts().map(el => [el, el.innerText]));
  const originalInvalid = new Set(invalid());
  const events = new AbortController();
  const loadingText = text => text.split('\\n').some(line => /^(loading|processing|saving|please wait)[.… ]*$/i.test(line.trim()));
  const editable = el => el.querySelector('input, textarea, select, [contenteditable=true]');
  // A complete meter can stay on screen after the work ends.
  const working = el => el.getAttribute('aria-busy') === 'true' ||
    (el.tagName === 'PROGRESS' ? el.position < 0 || el.value < el.max
    : el.getAttribute('role') === 'progressbar' && (!el.hasAttribute('aria-valuenow') ||
      Number(el.getAttribute('aria-valuenow')) < Number(el.getAttribute('aria-valuemax') ?? 100)));
  let control, form, anchors, reported;
  const capture = event => {
    if (control || !event.isTrusted || !(event.target instanceof Element)) return;
    control = event.target.closest('button, input, [role=button], textarea, select');
    if (!control) return;
    form = control.form ?? control.closest('form, [role=form]');
    const region = form?.parentElement ?? control.closest('main, [role=main]') ?? control.parentElement;
    if (!form && !(region && editable(region))) return;
    // The site can remove the region with the form; its nearest remaining ancestor then shows the change.
    anchors = [];
    for (let el = region; el; el = el.parentElement) anchors.push([el, el.innerText]);
  };
  if (!navigated) {
    document.addEventListener('invalid', event => {
      if (event.isTrusted && event.target instanceof Element) reported = event.target;
    }, { capture: true, signal: events.signal });
    for (const type of ['pointerdown', 'keydown', 'click'])
      document.addEventListener(type, capture, { capture: true, signal: events.signal });
  }
  let previous, since, wasBusy = false;
  return stop => {
    if (stop) return events.abort();
    if (document.readyState !== 'complete' ||
        [...document.querySelectorAll('[aria-busy=true], progress, [role=progressbar]')].some(el => visible(el) && working(el)) ||
        alerts().some(el => originalAlerts.get(el) !== el.innerText && loadingText(el.innerText))) {
      wasBusy = true;
      previous = undefined;
      return false;
    }
    const alert = alerts().find(el => !originalAlerts.has(el) ||
      (form?.contains(el) && originalAlerts.get(el) !== el.innerText));
    const field = invalid().find(el => !originalInvalid.has(el));
    let candidate;
    if (navigated) candidate = document.body?.innerText;
    else if (alert) candidate = alert.innerText;
    else if (field) candidate = field;
    else if (reported?.matches(':invalid') && visible(reported)) candidate = reported;
    else if (anchors && !control.isConnected) {
      const [anchor, before] = anchors.find(([el]) => el.isConnected) ?? [];
      if (anchor && anchor.innerText !== before) candidate = anchor.innerText;
    }
    if (previous !== candidate) {
      previous = candidate;
      since = performance.now();
    }
    // Plain replacement text can be an intermediate screen with no busy marker.
    const quiet = !wasBusy && !alert && !field && !reported ? 900 : 250;
    const loading = typeof candidate === 'string' && loadingText(candidate);
    return !!candidate && !loading && performance.now() - since >= quiet;
  };
})`;

/**
 * Watch the outcome of a click or Enter that waits for text. A lost execution
 * context or a busy page falls back to the text wait.
 */
async function startOutcome(tabId, deadline) {
  const state = stateOf(tabId);
  // A transfer that never ends keeps the page busy, so the text wait decides.
  const pending = new Set();
  state.requestWatches.add(pending);
  const initial = state.pageCommits;
  let generation = initial;
  let objectId;
  let closed = false;
  const release = (id) => {
    void send(tabId, "Runtime.callFunctionOn", { objectId: id, functionDeclaration: "function() { this(true); }" })
      .catch(() => null)
      .finally(() => send(tabId, "Runtime.releaseObject", { objectId: id }).catch(() => null));
  };
  const install = async () => {
    const current = (generation = state.pageCommits);
    const frameId = state.mainFrameId;
    if (!frameId) return;
    const world = await send(tabId, "Page.createIsolatedWorld", { frameId, worldName: WORLD }).catch(() => null);
    const answer =
      world &&
      (await send(tabId, "Runtime.evaluate", {
        expression: `${WATCH_OUTCOME}(${current !== initial})`,
        contextId: world.executionContextId,
      }).catch(() => null));
    const id = answer?.result?.objectId;
    if (!id) return;
    if (closed || current !== generation) release(id);
    else objectId = id;
  };
  // A request sent before the network events start is not counted.
  let networkReady = false;
  const network = send(tabId, "Network.enable").then(() => (networkReady = !closed), () => null);
  const outcome = {
    changed: false,
    async settled() {
      if (closed || !networkReady) return false;
      if (generation !== state.pageCommits) {
        // A same-document move keeps the old watch's listeners.
        if (objectId) release(objectId);
        objectId = undefined;
        await install();
      }
      if (!objectId || closed) return false;
      const answer = await send(tabId, "Runtime.callFunctionOn", {
        objectId,
        functionDeclaration: "function() { return this(false); }",
        returnByValue: true,
      }).catch(() => null);
      return answer?.result?.value === true && pending.size === 0 && generation === state.pageCommits;
    },
    dispose() {
      if (closed) return;
      closed = true;
      state.requestWatches.delete(pending);
      // After a detach, the tab can have a new attachment with its own watches.
      if (state.requestWatches.size === 0 && tabStates.get(tabId) === state)
        void send(tabId, "Network.disable").catch(() => null);
      if (objectId) release(objectId);
    },
  };
  await Promise.race([Promise.all([install(), network]), sleep(Math.min(100, (deadline - Date.now()) / 4))]);
  if (!networkReady) outcome.dispose();
  return outcome;
}

// ---- methods ----

const optString = (params, key) => (typeof params[key] === "string" ? params[key] : undefined);
// Time that an observed action keeps to return its result before the command deadline.
const OBSERVATION_RETURN_MS = 250;

const optNumber = (params, key) => (typeof params[key] === "number" ? params[key] : undefined);

/**
 * Run one tool call. `grant` is the chat's grant. `hooks.addTab` adds a tab
 * that the agent opened to it, `hooks.setCurrent` sets the current tab, and
 * `hooks.newTabOptions` gives the window and focus for a new tab.
 */
export async function call(grant, method, params, hooks, commandDeadline = Infinity) {
  const timeoutMs = Math.min(optNumber(params, "timeoutMs") ?? DEFAULT_TIMEOUT_MS, 60_000);
  // The server stops waiting at the command's deadline; so does the call.
  const deadline = Math.min(Date.now() + timeoutMs, commandDeadline, grant.expires_at * 1000);
  const result = async (tabId, extra = {}, outcome = null) => {
    const observed = method !== "snapshot" && (params.observe || params.waitForText != null);
    let tab;
    try {
      tab = await tabJson(grant, tabId);
    } catch (error) {
      if (!observed) throw error;
      // The action can close its own tab after its write ran.
      return { ...extra, observationError: "Action completed. Check the page with browser_snapshot before acting again." };
    }
    if (!observed) return { tab, ...extra };
    const reply = { tab, ...extra, actionCompleted: true };
    // A newly opened tab has joined the grant in storage. This call still has the original copy.
    const target = { ...grant, current: tabId };
    // The action selected its tab. A read that ends after the reply must not select it again.
    const observeHooks = { ...hooks, setCurrent: async () => {} };
    // The relay ends the command at `deadline`; the result must reach it first.
    const observeBy = deadline - OBSERVATION_RETURN_MS;
    const observe = async () => {
      let timedOut = false;
      if (params.waitForText != null) {
        // Keep part of the action's budget for evidence when the text never appears.
        const remaining = observeBy - Date.now();
        const waitUntil = observeBy - Math.min(500, Math.floor(remaining / 5));
        try {
          await call(
            target,
            "waitFor",
            { text: params.waitForText, timeoutMs: Math.max(1, waitUntil - Date.now()) },
            { ...observeHooks, outcome },
            waitUntil
          );
        } catch (error) {
          if (error?.code !== "timeout") throw error;
          timedOut = true;
        }
      }
      const snapshot = await call(target, "snapshot", {}, observeHooks, observeBy);
      // The text can appear after the wait's last read; the page tree is what the agent gets.
      const page = String(snapshot.text ?? "");
      if (outcome?.changed && !page.slice(page.indexOf("\n\n") + 2).includes(params.waitForText))
        return {
          ...reply,
          ...snapshot,
          observationStatus: "page_changed",
          expectedTextFound: false,
          observationMessage:
            "The page changed before the expected text appeared. Check the snapshot. Use browser_wait_for to keep waiting without repeating the action.",
        };
      if (!timedOut)
        return {
          ...reply,
          ...snapshot,
          observationStatus: "observed",
          ...(params.waitForText == null ? {} : { expectedTextFound: true }),
        };
      return {
        ...reply,
        ...snapshot,
        observationStatus: "condition_timeout",
        expectedTextFound: false,
        observationError:
          "Action completed. The wait expired. Check the current page below before acting. Do not repeat a write to get confirmation.",
      };
    };
    // A page that stops answering must not turn the completed action into an error.
    let timer;
    const expired = new Promise((_, reject) => {
      timer = setTimeout(() => reject(new OperationError("timeout", "")), Math.max(0, observeBy - Date.now()));
    });
    try {
      return await Promise.race([observe(), expired]);
    } catch {
      return { ...reply, observationError: "Action completed. Check the page with browser_snapshot before acting again." };
    } finally {
      clearTimeout(timer);
    }
  };
  switch (method) {
    case "status": {
      const tabs = await Promise.all(grant.tabs.map((tabId) => tabJson(grant, tabId).catch(() => null)));
      return { tabs: tabs.filter(Boolean), current: grant.current == null ? null : String(grant.current) };
    }
    case "open": {
      const url = optString(params, "url") === undefined ? undefined : normalizeUrl(params.url);
      if (url !== undefined && !isShared(grant, url)) throw fail(outsideMessage(url));
      if (params.newTab !== true && grant.current != null) {
        if (url === undefined) {
          // A side panel starts on an existing tab. The relay only attaches
          // it after site approval, even though open can list any tab.
          const tab = await checkTab(grant, grant.current, true);
          if (pageShared(grant, tab.url ?? "")) glowTab(grant, grant.current);
        } else {
          await sharedTab(grant, grant.current, { leaving: true, writable: true });
          await navigateTab(grant, grant.current, { url }, "domcontentloaded", deadline);
          glowTab(grant, grant.current);
        }
        return result(grant.current);
      }
      if (grant.tabs.length >= MAX_TABS)
        throw new OperationError("tab_limit", `This chat has ${MAX_TABS} tabs. Close one first.`);
      const { windowId, active } = await hooks.newTabOptions();
      if (Date.now() > deadline)
        throw new OperationError("timeout", "The call ran out of time before Chrome could act.");
      if (endedGrants.has(grant.id)) throw grantEndedError();
      const tab = await chrome.tabs.create({
        url: url ?? "about:blank",
        active,
        ...(windowId === undefined ? {} : { windowId }),
      });
      // Under control first: a tab that cannot be attached never joins the
      // grant. addTab lets the tab go when the grant ended meanwhile.
      await attach(tab.id);
      await hooks.addTab(tab.id);
      // A new tab starts on a blank page that is ready at once; wait until the
      // page of the URL commits.
      if (url !== undefined && url !== "about:blank")
        await poll(
          deadline,
          async () => {
            const current = await chrome.tabs.get(tab.id).catch(() => null);
            return current?.url && current.url !== "about:blank" ? true : undefined;
          },
          () => new OperationError("timeout", "The page did not start to load in time. Check browser_status.")
        );
      await waitForReady(tab.id, "domcontentloaded", deadline);
      glowTab(grant, tab.id);
      return result(tab.id);
    }
    case "navigate": {
      const tabId = resolveTab(grant, params);
      const url = optString(params, "url");
      const history = optString(params, "history");
      if ((url === undefined) === (history === undefined)) throw invalid("Pass exactly one of url or history.");
      if (history !== undefined && !["back", "forward", "reload"].includes(history))
        throw invalid("history must be back, forward or reload.");
      const wasAttached = !!tabStates.get(tabId)?.ready;
      try {
        await sharedTab(grant, tabId, { leaving: url !== undefined || history !== "reload", writable: true });
        await hooks.setCurrent(tabId);
        await navigateTab(grant, tabId, url === undefined ? { history } : { url: normalizeUrl(url) }, "load", deadline);
        // The new page has no glow yet
        glowTab(grant, tabId);
      } catch (error) {
        // A refused move from a page that the chat may not use leaves no
        // attachment behind.
        // A call that ran out of time may share the tab with a newer one.
        const stale = error?.code === "timeout" || Date.now() > deadline;
        const tab = wasAttached || stale ? null : await chrome.tabs.get(tabId).catch(() => null);
        // The lookup takes time: a newer call may own the session by now.
        if (tab && !pageShared(grant, tab.url ?? "") && Date.now() <= deadline) await detach(tabId);
        throw error;
      }
      return result(tabId);
    }
    case "snapshot": {
      const tabId = resolveTab(grant, params);
      await sharedTab(grant, tabId);
      const state = stateOf(tabId);
      if (state.dialog) throw dialogPending();
      if (optString(params, "screenshotPath") !== undefined)
        throw invalid("screenshot_path is not available in the user's Chrome.");
      await hooks.setCurrent(tabId);
      glowTab(grant, tabId);
      // A snapshot that ran past its deadline may end after a newer one; only
      // the newest snapshot that is still in time changes the tab's refs.
      const late = () =>
        new OperationError("timeout", "The snapshot ran out of time. Take a new one.");
      if (Date.now() > deadline) throw late();
      const mine = ++state.snapshots;
      const clears = state.refClears;
      // A same-document move changes the URL and not the refs.
      const page = state.pageCommits;
      // The header comes from the same page as the tree: read after the
      // selection, and a later move fails the snapshot.
      const tab = await sharedTab(grant, tabId);
      const owns = () => state.snapshots === mine && Date.now() <= deadline;
      const { text, refs } = await snapshotText(grant, tab);
      // A page that changed sites during the read gives no snapshot.
      await sharedTab(grant, tabId).catch((error) => {
        if (owns()) clearTabRefs(state);
        throw error;
      });
      const reply = await result(tabId, { text });
      if (!owns()) throw late();
      // The page changed or the user acted during the read: its refs and
      // its title and URL are old.
      if (state.refClears !== clears || state.pageCommits !== page)
        throw new OperationError("stale_ref", "The page changed during the snapshot. Take a new one.");
      state.refs = refs;
      return reply;
    }
    case "act": {
      const tabId = resolveTab(grant, params);
      await sharedTab(grant, tabId, { writable: true });
      await hooks.setCurrent(tabId);
      glowTab(grant, tabId);
      const submits = params.action === "click" || (params.action === "press" && params.key === "Enter");
      const outcome = submits && params.waitForText != null ? await startOutcome(tabId, deadline) : null;
      const watch = params.observe && params.waitForText == null && submits ? await watchChange(tabId, deadline) : null;
      try {
        let message;
        try {
          message = await act({ grant, tabId, deadline }, params);
          const budget = Math.min(900, Math.floor((deadline - Date.now()) / 2));
          if (watch && budget > 0 && !stateOf(tabId).dialog) {
            await Promise.race([
              send(tabId, "Runtime.callFunctionOn", {
                objectId: watch, functionDeclaration: "function(ms) { return this(ms); }",
                arguments: [{ value: budget }], awaitPromise: true,
              }).catch(() => null),
              sleep(budget),
            ]);
          }
        } finally {
          if (watch) void send(tabId, "Runtime.releaseObject", { objectId: watch }).catch(() => null);
        }
        return await result(tabId, message === undefined ? {} : { message }, outcome);
      } finally {
        outcome?.dispose();
      }
    }
    case "waitFor": {
      const tabId = resolveTab(grant, params);
      const target = { ref: optString(params, "ref"), selector: optString(params, "selector") };
      const text = optString(params, "text");
      const urlIncludes = optString(params, "urlIncludes");
      const hasTarget = target.ref !== undefined || target.selector !== undefined;
      if (!hasTarget && text === undefined && urlIncludes === undefined)
        throw invalid("Pass ref, selector, text or urlIncludes.");
      glowTab(grant, tabId);
      // A ref inside a child frame needs that frame's document unchanged; a
      // selector or a ref in the page itself needs only the page's.
      const refKey =
        target.ref === undefined
          ? undefined
          : String(target.ref).trim().replace(/^\[?(?:aria-)?ref=/, "").replace(/\]$/, "");
      const refFrame = refKey === undefined ? null : (stateOf(tabId).refs.get(refKey)?.frameId ?? null);
      const inChildFrame = refFrame !== null && refFrame !== stateOf(tabId).mainFrameId;
      // Text can match in a child frame, so a commit in any frame counts.
      const version = () =>
        inChildFrame || text !== undefined ? stateOf(tabId).commits : stateOf(tabId).pageCommits;
      const textCheck = `(document.body?.innerText ?? "").includes(${JSON.stringify(text)})`;
      // Only the conditions that the call passed: a body text read is costly
      const pageCheck = (withText) =>
        [
          urlIncludes === undefined ? null : `location.href.includes(${JSON.stringify(urlIncludes)})`,
          text === undefined || !withText ? null : textCheck,
        ]
          .filter(Boolean)
          .join(" && ") || "true";
      // The snapshot shows shared child frames, so the text can appear there.
      const childFrameHasText = async () => {
        const frames = await frameUrls(tabId).catch(() => new Map());
        const probe = async (frameId) => {
          const world = await send(tabId, "Page.createIsolatedWorld", { frameId, worldName: WORLD }).catch(() => null);
          const answer =
            world &&
            (await send(tabId, "Runtime.evaluate", {
              expression: textCheck,
              contextId: world.executionContextId,
              returnByValue: true,
            }).catch(() => null));
          return answer?.result?.value === true;
        };
        const children = [...frames.keys()].filter(
          (frameId) => frameId !== stateOf(tabId).mainFrameId && frameShared(grant, frames, frameId)
        );
        // A frame that does not answer counts as no match for this attempt; the next one asks again.
        const hits = children.map((frameId) => Promise.race([probe(frameId), sleep(FRAME_ANSWER_MS).then(() => false)]));
        return new Promise((resolve) => {
          let left = hits.length;
          if (left === 0) resolve(false);
          for (const hit of hits)
            void hit.then((yes) => {
              if (yes) resolve(true);
              else if (--left === 0) resolve(false);
            });
        });
      };
      const tabClosed = async () => !(await chrome.tabs.get(tabId).catch(() => null));
      const found = async () => {
        // Every check of one attempt reads the same document.
        const before = version();
        // Read the page with the text, then without it when a child frame has the text.
        const check = async (read) => {
          if ((await read(true)) === true) return true;
          if (text === undefined) return false;
          return (await childFrameHasText()) && (await read(false)) === true;
        };
        if (target.ref === undefined && target.selector !== undefined) {
          // One evaluation checks the selector with the text and the URL, so
          // a match means that all of them held at the same moment.
          const read = async (withText) => {
            const expression =
              `(() => { let element; try { element = document.querySelector(${JSON.stringify(target.selector)}); }` +
              ` catch { return "bad"; } return !!element && ${pageCheck(withText)}; })()`;
            const answer = await send(tabId, "Runtime.evaluate", { expression, returnByValue: true }).catch(() => null);
            if (!answer && (await tabClosed())) throw fail("The tab closed.");
            if (answer?.result?.value === "bad") throw invalid(`Bad selector: ${String(target.selector).slice(0, 200)}`);
            return answer?.result?.value;
          };
          if (!(await check(read))) return false;
          return version() === before;
        }
        if (urlIncludes !== undefined || text !== undefined) {
          // One read of one document checks both.
          const read = async (withText) => {
            const answer = await send(tabId, "Runtime.evaluate", {
              expression: pageCheck(withText),
              returnByValue: true,
            }).catch(() => null);
            if (!answer && (await tabClosed())) throw fail("The tab closed.");
            return answer?.result?.value;
          };
          if (!(await check(read))) return false;
        }
        if (!hasTarget) return version() === before;
        try {
          await resolveTarget(grant, tabId, target, 0);
          // The page changed between the checks: try again.
          return version() === before;
        } catch (error) {
          // Only a selector without a match waits on; a stale ref, a bad
          // selector or a frame that the chat may not use ends the wait.
          if (error.code !== "timeout") throw error;
          return false;
        }
      };
      return poll(
        deadline,
        async () => {
          // A tab that left the shared sites ends the wait, and a match
          // counts only while the tab is still on a shared site.
          await sharedTab(grant, tabId);
          if (stateOf(tabId).dialog) throw dialogPending();
          const before = version();
          if (!(await found())) {
            // A settled outcome of the action ends an observed wait.
            if (!(await hooks.outcome?.settled())) return undefined;
            // The text can appear while the outcome settles.
            if (!(await found())) {
              await sharedTab(grant, tabId);
              hooks.outcome.changed = true;
              return result(tabId);
            }
          }
          await sharedTab(grant, tabId);
          const reply = await result(tabId);
          // A document that moved after the match did not match: check again.
          return version() !== before ? undefined : reply;
        },
        () => new OperationError("timeout", `The page did not match within ${timeoutMs}ms.`)
      );
    }
    case "dialog": {
      const tabId = resolveTab(grant, params);
      await sharedTab(grant, tabId);
      if (typeof params.accept !== "boolean") throw invalid("accept is required.");
      if (isHumanControlled(tabId)) throw humanControlError(tabId);
      const state = stateOf(tabId);
      if (!state.dialog) throw fail("No dialog is pending.");
      // A dialog of a site that the user did not share is the user's to answer.
      if (!grant.origins.includes(originOf(state.dialog.origin)))
        throw fail("A dialog from a site that this chat may not use is open. Ask the user to close it.");
      await checkLive({ grant, tabId, deadline });
      const promptText = optString(params, "promptText");
      await send(tabId, "Page.handleJavaScriptDialog", {
        accept: params.accept,
        ...(promptText === undefined ? {} : { promptText }),
      });
      state.dialog = null;
      clearTabRefs(state);
      await hooks.setCurrent(tabId);
      glowTab(grant, tabId);
      return result(tabId);
    }
    case "evaluate":
      throw fail("Page scripts do not run in the user's Chrome.");
    default:
      throw invalid(`Unknown method ${String(method).slice(0, 50)}.`);
  }
}

// Page functions for act; `this` is the element.

function editKind() {
  if (this.isContentEditable) return "ok";
  if (this.tagName === "TEXTAREA") return this.disabled || this.readOnly ? "no" : "ok";
  if (this.tagName !== "INPUT") return "no";
  const type = (this.getAttribute("type") || "text").toLowerCase();
  if (type === "password") return "password";
  if (this.disabled || this.readOnly) return "no";
  if (["date", "time", "datetime-local", "month", "week"].includes(type)) return "picker";
  return ["text", "search", "email", "url", "tel", "number"].includes(type) ? "ok" : "no";
}

function setPickerValue(value) {
  // Check the value on a detached field first, so a bad value leaves the
  // live field and its listeners alone.
  const probe = this.ownerDocument.createElement("input");
  probe.type = this.type;
  // Chrome takes "2026-12-01 13:30" for datetime-local as T-separated.
  probe.value = this.type === "datetime-local" ? value.replace(" ", "T") : value;
  if (probe.value === "") return null;
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(this, probe.value);
  this.dispatchEvent(new Event("input", { bubbles: true }));
  this.dispatchEvent(new Event("change", { bubbles: true }));
  return { wrote: probe.value, kept: this.value };
}

function selectOptions(wanted) {
  if (this.tagName !== "SELECT") return { error: "The element is not a <select>." };
  const options = [...this.options];
  const picked = wanted.map((value) =>
    options.find((option) => option.value === value || option.label === value || option.text.trim() === value)
  );
  if (picked.some((option) => !option)) return { error: "No option matches." };
  if (!this.multiple && picked.length > 1) return { error: "The <select> takes one value." };
  for (const option of options) option.selected = picked.includes(option);
  this.dispatchEvent(new Event("input", { bubbles: true }));
  this.dispatchEvent(new Event("change", { bubbles: true }));
  return { labels: picked.map((option) => option.label) };
}

function selectAll() {
  if (typeof this.select === "function") this.select();
  else this.ownerDocument.getSelection().selectAllChildren(this);
}

/** Run one page action; returns a message for the result, if any. */
async function act(ctx, params) {
  const { grant, tabId, deadline } = ctx;
  const action = optString(params, "action");
  const target = { ref: optString(params, "ref"), selector: optString(params, "selector") };
  const hasTarget = target.ref !== undefined || target.selector !== undefined;
  const element = () => resolveTarget(grant, tabId, target, deadline);
  // The target and how to find it again: a ref does not outlive its node.
  const settleTarget = async () => ({
    objectId: await element(),
    selector: target.ref === undefined ? target.selector : undefined,
  });
  switch (action) {
    case "click":
    case "hover": {
      const x = optNumber(params, "x");
      const y = optNumber(params, "y");
      if (!hasTarget && (x === undefined || y === undefined))
        throw invalid(`${action} needs ref, selector, or x and y.`);
      const goal = hasTarget ? await settleTarget() : null;
      let point = goal ? await actionPoint(ctx, goal.objectId) : { x, y };
      await checkPoint(grant, tabId, point);
      const button = optString(params, "button") ?? "left";
      if (action === "click" && !["left", "right", "middle"].includes(button))
        throw invalid("button must be left, right or middle.");
      await showCursor(ctx, point, "move");
      point = await settle(ctx, goal, point);
      await mouse(ctx, "mouseMoved", point);
      if (action === "hover") return undefined;
      await showCursor(ctx, point, "click");
      point = await settle(ctx, goal, point);
      const clickCount = Math.min(Math.max(optNumber(params, "clickCount") ?? 1, 1), 3);
      for (let count = 1; count <= clickCount; count += 1) {
        // The move, or the click before, can show another frame at the point.
        await checkPoint(grant, tabId, point);
        await mouse(ctx, "mousePressed", point, { button, clickCount: count });
        await mouse(ctx, "mouseReleased", point, { button, clickCount: count });
      }
      return undefined;
    }
    case "type": {
      const text = optString(params, "text");
      if (text === undefined) throw invalid("type needs text.");
      // Without a target, type into the focused element, as the sandbox's browser does.
      const objectId = hasTarget
        ? await element()
        : (await send(tabId, "Runtime.evaluate", { expression: ACTIVE_ELEMENT })).result.objectId;
      if (!objectId)
        throw new OperationError("not_editable", "No field has focus. Pass ref or selector, or click the field first.");
      const kind = await callOn(tabId, objectId, editKind);
      if (kind === "password") throw passwordRefused();
      if (kind === "picker") {
        // Picker fields take a whole value, not typed text.
        await checkLive(ctx);
        const set = await callOn(tabId, objectId, setPickerValue, [text]);
        if (!set)
          throw invalid(
            "The field did not take the value. Use its value format, " +
              "such as 2026-12-01, 13:30, 2026-12-01T13:30, 2026-12 or 2026-W49."
          );
        // The page's own handlers may change a valid value.
        if (set.kept !== set.wrote)
          throw fail("The page changed the value. Check the field.");
        return undefined;
      }
      if (kind !== "ok") throw new OperationError("not_editable", "The element is not an editable field.");
      await checkLive(ctx);
      await send(tabId, "DOM.focus", { objectId });
      await checkFocus(grant, tabId);
      if (params.clear === true) {
        await callOn(tabId, objectId, selectAll);
        if (text === "") await pressKey(ctx, "Delete");
      }
      if (text !== "") await input(ctx, "Input.insertText", { text });
      return undefined;
    }
    case "select": {
      const values = Array.isArray(params.values) ? params.values.map(String) : undefined;
      if (!hasTarget || values === undefined) throw invalid("select needs ref or selector, and values.");
      const objectId = await element();
      await checkLive(ctx);
      const selected = await callOn(tabId, objectId, selectOptions, [values]);
      if (selected?.error) throw fail(selected.error);
      return `Selected: ${selected.labels.join(", ")}`;
    }
    case "drag": {
      const targetRef = optString(params, "targetRef");
      if (!hasTarget || targetRef === undefined) throw invalid("drag needs ref or selector, and targetRef.");
      const source = await settleTarget();
      const fromId = source.objectId;
      await actionPoint(ctx, fromId);
      const destination = { objectId: await resolveTarget(grant, tabId, { ref: targetRef }, deadline), selector: undefined };
      let to = await actionPoint(ctx, destination.objectId);
      // The scroll to the target can move the source: read its point again.
      let from = await actionPoint(ctx, fromId, { scroll: false });
      await checkPoint(grant, tabId, from);
      await checkPoint(grant, tabId, to);
      await showCursor(ctx, from, "move");
      from = await settle(ctx, source, from);
      // The page can move the drop target during the glide too.
      to = await settle(ctx, destination, to, { follow: false });
      await mouse(ctx, "mouseMoved", from);
      await checkPoint(grant, tabId, from);
      await mouse(ctx, "mousePressed", from, { button: "left", clickCount: 1 });
      let released = false;
      // The last point that got the mouse; a failed drag lets go there
      let at = from;
      try {
        for (let step = 1; step <= 5; step += 1) {
          const point = { x: from.x + ((to.x - from.x) * step) / 5, y: from.y + ((to.y - from.y) * step) / 5 };
          // With the button down, nothing waits for the cursor.
          void showCursor(ctx, point, "move", { glide: false });
          await mouse(ctx, "mouseMoved", point, { button: "left", buttons: 1 });
          at = point;
        }
        await mouse(ctx, "mouseReleased", to, { button: "left", clickCount: 1 });
        released = true;
      } finally {
        // A drag that fails after the press still lets go of the button,
        // where the mouse is, not at the planned drop.
        if (!released)
          await send(tabId, "Input.dispatchMouseEvent", {
            type: "mouseReleased",
            x: at.x,
            y: at.y,
            button: "left",
            clickCount: 1,
          }).catch(() => {});
      }
      return undefined;
    }
    case "press": {
      const key = optString(params, "key");
      if (!key) throw invalid("press needs key.");
      await checkFocus(grant, tabId);
      await pressKey(ctx, key, Array.isArray(params.modifiers) ? params.modifiers.map(String) : []);
      return undefined;
    }
    case "scroll": {
      let point;
      const goal = hasTarget ? await settleTarget() : null;
      if (goal) point = await actionPoint(ctx, goal.objectId);
      else {
        const { cssLayoutViewport: view } = await send(tabId, "Page.getLayoutMetrics");
        point = { x: view.clientWidth / 2, y: view.clientHeight / 2 };
      }
      await checkPoint(grant, tabId, point);
      const deltaX = optNumber(params, "deltaX") ?? 0;
      const deltaY = optNumber(params, "deltaY") ?? (optNumber(params, "deltaX") === undefined ? 400 : 0);
      const visible = await showCursor(ctx, point, "move");
      point = await settle(ctx, goal, point);
      // A tab that shows scrolls in small steps, like a wheel; others at once.
      const steps = visible
        ? Math.min(Math.max(Math.round(Math.max(Math.abs(deltaX), Math.abs(deltaY)) / SCROLL_STEP_PX), 1), SCROLL_MAX_STEPS)
        : 1;
      for (let step = 0; step < steps; step += 1) {
        if (step > 0) {
          await sleep(SCROLL_STEP_MS);
          // A frame can scroll under the point between steps.
          await checkPoint(grant, tabId, point);
        }
        await mouse(ctx, "mouseWheel", point, { deltaX: deltaX / steps, deltaY: deltaY / steps });
      }
      return undefined;
    }
    case "upload":
      throw fail("upload is not available in the user's Chrome.");
    default:
      throw invalid("action must be click, type, hover, select, drag, press or scroll.");
  }
}
