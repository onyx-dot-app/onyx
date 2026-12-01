// Drives the tabs that the user shared with a chat, through the Chrome
// DevTools Protocol (chrome.debugger). It answers the same methods, with the
// same result shapes, as the browser service in the chat VM
// (deployment/craft-runtime/browser-service/src/service.ts).

const DEFAULT_TIMEOUT_MS = 15_000;
const MAX_SNAPSHOT_CHARS = 20_000;
const MAX_TABS = 8;
const POLL_MS = 100;
const PREVIEW_MAX_PX = 1280;
// User input in a tab holds it this long after the last input.
const HUMAN_HOLD_MS = 8_000;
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
const passwordRefused = () => fail("Onyx does not type into password fields. Ask the user to type it.");
const outsideMessage = (url) =>
  `${originOf(url) ?? url} is not a site that this chat may use yet. ` +
  "Open the page URL with browser_open, so Onyx asks the user to allow the site.";

function humanControlError(tabId) {
  const seconds = Math.max(1, Math.ceil(((tabStates.get(tabId)?.humanUntil ?? 0) - Date.now()) / 1000));
  return new OperationError(
    "human_control",
    `The user is using this tab. Control returns ${HUMAN_HOLD_MS / 1000} seconds after their last input, ` +
      `in about ${seconds} seconds if they stop now. Wait at least that long before you try again, ` +
      "or ask the user in chat to stop."
  );
}

// Reports trusted user input in the page and the frames it can reach (same
// origin); new documents get it from Page.addScriptToEvaluateOnNewDocument.
const HUMAN_INPUT_SCRIPT = `(() => {
  const hook = (win) => {
    try {
      if (!win.__onyxHumanHooked) {
        win.__onyxHumanHooked = true;
        for (const type of ["pointerdown", "keydown"]) {
          win.addEventListener(type, (event) => {
            if (!event.isTrusted) return;
            try { ${HUMAN_BINDING}(type); } catch {}
          }, true);
        }
      }
      for (let i = 0; i < win.frames.length; i += 1) hook(win.frames[i]);
    } catch {}
  };
  hook(window);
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
      dialog: null,
      dialogWaiters: [],
      ready: null,
      humanUntil: 0,
      humanTimer: null,
      agentInputUntil: 0,
    });
  }
  return tabStates.get(tabId);
}

/** Mark a grant as ended, so its running calls stop. */
export function grantEnded(grantId) {
  endedGrants.add(grantId);
}

export function forgetTab(tabId) {
  clearTimeout(tabStates.get(tabId)?.humanTimer);
  tabStates.delete(tabId);
}

export function isHumanControlled(tabId) {
  return (tabStates.get(tabId)?.humanUntil ?? 0) > Date.now();
}

// control(tabId): the user took or gave back a tab. frame(tabId, frame): a
// screencast frame. pointer(tabId, phase, x, y): the driver moved or clicked.
let controlListener = () => {};
let frameListener = () => {};
let pointerListener = () => {};
export function onControlChange(listener) {
  controlListener = listener;
}
export function onFrame(listener) {
  frameListener = listener;
}
export function onPointer(listener) {
  pointerListener = listener;
}

const send = (tabId, method, params = {}) => chrome.debugger.sendCommand({ tabId }, method, params);
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/** Call `attempt` every POLL_MS until it gives a value, and throw `onTimeout()`
 * at the deadline. */
async function poll(deadline, attempt, onTimeout) {
  for (;;) {
    const value = await attempt();
    if (value !== undefined) return value;
    if (Date.now() >= deadline) throw onTimeout();
    await sleep(POLL_MS);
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
    for (const domain of ["Page", "DOM", "Runtime"]) await send(tabId, `${domain}.enable`);
    await send(tabId, "Runtime.addBinding", { name: HUMAN_BINDING });
    await send(tabId, "Page.addScriptToEvaluateOnNewDocument", { source: HUMAN_INPUT_SCRIPT });
    await send(tabId, "Runtime.evaluate", { expression: HUMAN_INPUT_SCRIPT });
  })().catch(async (error) => {
    state.ready = null;
    // A half-set-up attachment goes, so nothing stays attached to the tab.
    await chrome.debugger.detach({ tabId }).catch(() => {});
    throw fail(`Could not control the tab: ${error?.message ?? error}`);
  });
  return state.ready;
}

export async function detach(tabId) {
  tabStates.delete(tabId);
  await chrome.debugger.detach({ tabId }).catch(() => {});
}

/** Debugger events of attached tabs. */
export function handleEvent({ tabId }, method, params) {
  const state = tabStates.get(tabId);
  if (!state) return;
  const now = Date.now();
  if (method === "Page.javascriptDialogOpening") {
    const message = String(params.message ?? "").slice(0, 2000);
    state.dialog = { type: params.type, message, origin: params.url ?? "" };
    state.refs.clear();
    for (const resolve of state.dialogWaiters.splice(0)) resolve();
  } else if (method === "Page.javascriptDialogClosed") {
    state.dialog = null;
  } else if (method === "Page.screencastFrame") {
    send(tabId, "Page.screencastFrameAck", { sessionId: params.sessionId }).catch(() => {});
    frameListener(tabId, params);
  } else if (method === "Page.frameNavigated") {
    if (!params.frame?.parentId) state.refs.clear();
  } else if (
    method === "Runtime.bindingCalled" &&
    params.name === HUMAN_BINDING &&
    now > state.agentInputUntil + AGENT_INPUT_MARGIN_MS
  ) {
    const taken = state.humanUntil <= now;
    state.humanUntil = now + HUMAN_HOLD_MS;
    state.refs.clear();
    clearTimeout(state.humanTimer);
    state.humanTimer = setTimeout(() => controlListener(tabId), HUMAN_HOLD_MS + 50);
    if (taken) controlListener(tabId);
  }
}

// ---- preview ----

/** Start small JPEG frames of a tab, one each time the page changes; Chrome
 * sends the next one after an ack. The preview takes its own picture. */
export async function startScreencast(tabId) {
  await attach(tabId);
  await send(tabId, "Page.startScreencast", { format: "jpeg", quality: 30, maxWidth: 480, maxHeight: 480 });
}

export async function stopScreencast(tabId) {
  await send(tabId, "Page.stopScreencast").catch(() => {});
}

/** A JPEG of the tab's viewport, with the boxes of the frames on it from
 * other sites. The boxes are read before and after the picture; a page that
 * changed between the two gives null, so the boxes always fit the picture. */
export async function capturePreview(grant, tabId) {
  const before = await foreignFrameBoxes(grant, tabId);
  if (!before) return null;
  const { cssVisualViewport: view } = await send(tabId, "Page.getLayoutMetrics");
  const { pageX: x, pageY: y, clientWidth: width, clientHeight: height } = view;
  const scale = Math.min(1, PREVIEW_MAX_PX / Math.max(width, height));
  const { data } = await send(tabId, "Page.captureScreenshot", {
    format: "jpeg",
    quality: 60,
    clip: { x, y, width, height, scale },
  });
  const after = await foreignFrameBoxes(grant, tabId);
  if (!after || JSON.stringify(after) !== JSON.stringify(before)) return null;
  return { data, width, height, boxes: after.boxes };
}

/** The viewport boxes of the frames that are not on a shared site, with the
 * page's URL and scroll position. A frame from another site runs in its own
 * process and is missing from the frame tree, so it counts as not shared.
 * Null when the page itself is not shared or Chrome cannot tell. */
async function foreignFrameBoxes(grant, tabId) {
  try {
    const frames = await frameUrls(tabId);
    const { root } = await send(tabId, "DOM.getDocument", { depth: -1, pierce: true });
    const [pageUrl = "-"] = frames.values();
    if (!isShared(grant, pageUrl)) return null;
    const boxes = [];
    const pending = [root];
    while (pending.length > 0) {
      const node = pending.pop();
      pending.push(...(node.children ?? []), ...(node.shadowRoots ?? []));
      if (node.contentDocument) pending.push(node.contentDocument);
      if (!node.frameId || frameShared(grant, frames, node.frameId)) continue;
      // A frame that is not laid out has no box and shows nothing.
      const box = await send(tabId, "DOM.getBoxModel", { nodeId: node.nodeId }).catch(() => null);
      if (!box) continue;
      const xs = box.model.border.filter((_, i) => i % 2 === 0);
      const ys = box.model.border.filter((_, i) => i % 2 === 1);
      const [x, y] = [Math.min(...xs), Math.min(...ys)];
      boxes.push({ x, y, width: Math.max(...xs) - x, height: Math.max(...ys) - y });
    }
    const { cssVisualViewport: view } = await send(tabId, "Page.getLayoutMetrics");
    return { pageUrl, boxes, scrollX: view.pageX, scrollY: view.pageY };
  } catch {
    return null;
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

export function isShared(grant, url) {
  // Blank and srcdoc documents take the origin of the shared page around them.
  if (url === "about:blank" || url === "about:srcdoc" || url === "") return true;
  return grant.origins.includes(originOf(url));
}

/** Each frame's URL by frame ID, the page's own frame first. */
async function frameUrls(tabId) {
  const urls = new Map();
  const walk = ({ frame, childFrames = [] }) => {
    urls.set(frame.id, frame.url);
    childFrames.forEach(walk);
  };
  walk((await send(tabId, "Page.getFrameTree")).frameTree);
  return urls;
}

const frameShared = (grant, frames, frameId) => isShared(grant, frames.get(frameId) ?? "-");

async function tabJson(grant, tabId) {
  const tab = await chrome.tabs.get(tabId);
  const { dialog } = stateOf(tabId);
  const shared = isShared(grant, tab.url ?? "");
  return {
    id: String(tab.id),
    url: shared ? (tab.url ?? "") : "(a site that this chat may not use)",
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
      throw new OperationError("tab_not_found", "This chat has no tab yet. Open one with browser_open.");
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
  if (endedGrants.has(grant.id)) throw grantEndedError();
  const tab = await chrome.tabs.get(tabId).catch(() => null);
  if (!tab) throw new OperationError("tab_not_found", "The tab closed.");
  // The tab's own site may be private: the refusal does not name it.
  if (!leaving && !isShared(grant, tab.url ?? ""))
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
  const location = { x: Math.round(x), y: Math.round(y), ignorePointerEventsNone: true };
  const answer = await send(tabId, "DOM.getNodeForLocation", location).catch(() => null);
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
  const world = await send(tabId, "Page.createIsolatedWorld", { frameId, worldName: "onyx" }).catch(() => null);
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

/** The page's accessibility tree as text. Each element gets a ref that act
 * calls use until the next snapshot or navigation. */
async function snapshotText(grant, tab, state) {
  const tabId = tab.id;
  const frames = await frameUrls(tabId);
  refGeneration += 1;
  const generation = refGeneration.toString(36);
  state.refs.clear();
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

  const renderTree = async (nodes, level, frameDepth) => {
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
        state.refs.set(ref, backendNodeId);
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
        const frameId = await iframeFrameId(tabId, backendNodeId);
        let frameNodes = null;
        if (frameId && frameShared(grant, frames, frameId)) frameNodes = await axTree(tabId, frameId).catch(() => null);
        if (frameNodes && !frameShared(grant, await frameUrls(tabId), frameId)) frameNodes = null;
        if (frameNodes?.length) await renderTree(frameNodes, level + 1, frameDepth + 1);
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
  return lines.join("\n");
}

// ---- elements and input ----

/** The element of a snapshot ref or a CSS selector. A selector waits for a
 * match until the deadline. */
async function resolveTarget(tabId, { ref, selector }, deadline) {
  if (ref !== undefined) {
    const key = String(ref).trim().replace(/^\[?(?:aria-)?ref=/, "").replace(/\]$/, "");
    const backendNodeId = stateOf(tabId).refs.get(key);
    const answer =
      backendNodeId === undefined ? null : await send(tabId, "DOM.resolveNode", { backendNodeId }).catch(() => null);
    if (answer) return answer.object.objectId;
    throw new OperationError(
      "stale_ref",
      "This element ref is stale or belongs to another tab. Take a fresh snapshot and use its refs."
    );
  }
  if (selector === undefined) throw invalid("Pass ref or selector.");
  const shown = String(selector).slice(0, 200);
  const expression = `document.querySelector(${JSON.stringify(selector)})`;
  return poll(
    deadline,
    async () => {
      const { result, exceptionDetails } = await send(tabId, "Runtime.evaluate", { expression });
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
async function actionPoint(ctx, objectId) {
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
      await send(tabId, "DOM.scrollIntoViewIfNeeded", { objectId }).catch(() => {});
      const { quads: [quad] = [] } = await send(tabId, "DOM.getContentQuads", { objectId }).catch(() => ({}));
      if (!quad) return undefined;
      const x = (quad[0] + quad[2] + quad[4] + quad[6]) / 4;
      const y = (quad[1] + quad[3] + quad[5] + quad[7]) / 4;
      if (await callOn(tabId, objectId, hitTest, [x, y]).catch(() => true)) return { x, y };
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
  state.agentInputUntil = Date.now() + 1_000;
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
    state.agentInputUntil = Date.now();
  }
}

const mouse = (ctx, type, { x, y }, extra = {}) => input(ctx, "Input.dispatchMouseEvent", { type, x, y, ...extra });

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
  await poll(
    deadline,
    async () => {
      const answer = await send(tabId, "Runtime.evaluate", { expression: "document.readyState" }).catch(() => null);
      const ready = answer?.result?.value;
      if (ready === "complete" || (readiness === "domcontentloaded" && ready === "interactive")) return true;
      return stateOf(tabId).dialog ? true : undefined;
    },
    () =>
      new OperationError(
        "timeout",
        "The page did not finish loading in time. Check it with browser_status or browser_snapshot before you retry."
      )
  );
}

async function navigateTab(grant, tabId, target, readiness, deadline) {
  // A move to an allowed URL may leave any site; a history move may not.
  await checkLive({ grant, tabId, deadline, leaving: target.url !== undefined });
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
    await checkLive({ grant, tabId, deadline });
    await send(tabId, "Page.navigateToHistoryEntry", { entryId: entry.id });
    // A page restored from the back-forward cache stays "interactive" with
    // the debugger attached, so a history move waits for its parsed page.
    readiness = "domcontentloaded";
  }
  stateOf(tabId).refs.clear();
  await sleep(POLL_MS);
  await waitForReady(tabId, readiness, deadline);
}

// ---- methods ----

const optString = (params, key) => (typeof params[key] === "string" ? params[key] : undefined);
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
  const result = async (tabId, extra = {}) => ({ tab: await tabJson(grant, tabId), ...extra });
  switch (method) {
    case "status": {
      const tabs = await Promise.all(grant.tabs.map((tabId) => tabJson(grant, tabId).catch(() => null)));
      return { tabs: tabs.filter(Boolean), current: grant.current == null ? null : String(grant.current) };
    }
    case "open": {
      const url = optString(params, "url") === undefined ? undefined : normalizeUrl(params.url);
      if (url !== undefined && !isShared(grant, url)) throw fail(outsideMessage(url));
      if (params.newTab !== true && grant.current != null) {
        await sharedTab(grant, grant.current, { leaving: url !== undefined, writable: true });
        if (url !== undefined) await navigateTab(grant, grant.current, { url }, "domcontentloaded", deadline);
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
      await waitForReady(tab.id, "domcontentloaded", deadline);
      return result(tab.id);
    }
    case "navigate": {
      const tabId = resolveTab(grant, params);
      const url = optString(params, "url");
      const history = optString(params, "history");
      await sharedTab(grant, tabId, { leaving: url !== undefined, writable: true });
      if ((url === undefined) === (history === undefined)) throw invalid("Pass exactly one of url or history.");
      if (history !== undefined && !["back", "forward", "reload"].includes(history))
        throw invalid("history must be back, forward or reload.");
      await hooks.setCurrent(tabId);
      await navigateTab(grant, tabId, url === undefined ? { history } : { url: normalizeUrl(url) }, "load", deadline);
      return result(tabId);
    }
    case "snapshot": {
      const tabId = resolveTab(grant, params);
      const tab = await sharedTab(grant, tabId);
      const state = stateOf(tabId);
      if (state.dialog) throw dialogPending();
      if (optString(params, "screenshotPath") !== undefined)
        throw invalid("screenshot_path is not available in the user's Chrome.");
      await hooks.setCurrent(tabId);
      const text = await snapshotText(grant, tab, state);
      // A page that changed sites during the read gives no snapshot.
      await sharedTab(grant, tabId).catch((error) => {
        state.refs.clear();
        throw error;
      });
      return result(tabId, { text });
    }
    case "act": {
      const tabId = resolveTab(grant, params);
      await sharedTab(grant, tabId, { writable: true });
      await hooks.setCurrent(tabId);
      const message = await act({ grant, tabId, deadline }, params);
      return result(tabId, message === undefined ? {} : { message });
    }
    case "waitFor": {
      const tabId = resolveTab(grant, params);
      const target = { ref: optString(params, "ref"), selector: optString(params, "selector") };
      const text = optString(params, "text");
      const urlIncludes = optString(params, "urlIncludes");
      const hasTarget = target.ref !== undefined || target.selector !== undefined;
      if (!hasTarget && text === undefined && urlIncludes === undefined)
        throw invalid("Pass ref, selector, text or urlIncludes.");
      const found = async () => {
        if (urlIncludes !== undefined || text !== undefined) {
          // One read of one document checks both.
          const expression =
            `location.href.includes(${JSON.stringify(urlIncludes ?? "")}) && ` +
            `(document.body?.innerText ?? "").includes(${JSON.stringify(text ?? "")})`;
          const answer = await send(tabId, "Runtime.evaluate", { expression, returnByValue: true }).catch(() => null);
          if (answer?.result?.value !== true) return false;
        }
        if (!hasTarget) return true;
        try {
          await resolveTarget(tabId, target, 0);
          return true;
        } catch (error) {
          // A stale ref ends the wait; a selector without a match waits on.
          if (error.code === "stale_ref") throw error;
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
          if (!(await found())) return undefined;
          await sharedTab(grant, tabId);
          return result(tabId);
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
      state.refs.clear();
      await hooks.setCurrent(tabId);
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
  if (probe.value === "") return false;
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(this, probe.value);
  this.dispatchEvent(new Event("input", { bubbles: true }));
  this.dispatchEvent(new Event("change", { bubbles: true }));
  return this.value === probe.value;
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
  const element = () => resolveTarget(tabId, target, deadline);
  switch (action) {
    case "click":
    case "hover": {
      const x = optNumber(params, "x");
      const y = optNumber(params, "y");
      if (!hasTarget && (x === undefined || y === undefined))
        throw invalid(`${action} needs ref, selector, or x and y.`);
      const point = hasTarget ? await actionPoint(ctx, await element()) : { x, y };
      await checkPoint(grant, tabId, point);
      const button = optString(params, "button") ?? "left";
      if (action === "click" && !["left", "right", "middle"].includes(button))
        throw invalid("button must be left, right or middle.");
      await mouse(ctx, "mouseMoved", point);
      pointerListener(tabId, action === "hover" ? "move" : "click", point.x, point.y);
      if (action === "hover") return undefined;
      const clickCount = Math.min(Math.max(optNumber(params, "clickCount") ?? 1, 1), 3);
      for (let count = 1; count <= clickCount; count += 1) {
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
        if (await callOn(tabId, objectId, setPickerValue, [text])) return undefined;
        throw invalid(
          "The field did not take the value. Use its value format, " +
            "such as 2026-12-01, 13:30, 2026-12-01T13:30, 2026-12 or 2026-W49."
        );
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
      const from = await actionPoint(ctx, await element());
      const to = await actionPoint(ctx, await resolveTarget(tabId, { ref: targetRef }, deadline));
      await checkPoint(grant, tabId, from);
      await checkPoint(grant, tabId, to);
      await mouse(ctx, "mouseMoved", from);
      pointerListener(tabId, "click", from.x, from.y);
      await mouse(ctx, "mousePressed", from, { button: "left", clickCount: 1 });
      for (let step = 1; step <= 5; step += 1) {
        const point = { x: from.x + ((to.x - from.x) * step) / 5, y: from.y + ((to.y - from.y) * step) / 5 };
        await mouse(ctx, "mouseMoved", point, { button: "left", buttons: 1 });
      }
      await mouse(ctx, "mouseReleased", to, { button: "left", clickCount: 1 });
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
      if (hasTarget) point = await actionPoint(ctx, await element());
      else {
        const { cssLayoutViewport: view } = await send(tabId, "Page.getLayoutMetrics");
        point = { x: view.clientWidth / 2, y: view.clientHeight / 2 };
      }
      await checkPoint(grant, tabId, point);
      const deltaX = optNumber(params, "deltaX") ?? 0;
      const deltaY = optNumber(params, "deltaY") ?? (optNumber(params, "deltaX") === undefined ? 400 : 0);
      await mouse(ctx, "mouseWheel", point, { deltaX, deltaY });
      return undefined;
    }
    case "upload":
      throw fail("upload is not available in the user's Chrome.");
    default:
      throw invalid("action must be click, type, hover, select, drag, press or scroll.");
  }
}
