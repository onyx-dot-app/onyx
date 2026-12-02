// The graph links and form controls also work without JavaScript.
(() => {
  const form = document.querySelector(".workspace");
  const viewport = form.querySelector(".graph-viewport");
  const graph = viewport.querySelector(".graph-canvas");
  const toolbar = form.querySelector(".graph-toolbar");
  const picker = document.querySelector(".pane-picker");
  const historyPanel = form.querySelector(".history");
  const transcript = historyPanel.querySelector(".transcript");
  const messages = Array.from(
    transcript.querySelectorAll(".message[data-key]")
  );
  const sections = Array.from(
    transcript.querySelectorAll("details[data-section]")
  );
  const tabs = Array.from(historyPanel.querySelectorAll('[role="tab"]'));
  const stateKey = "prompt-visualizer.navigation";
  const linkedTab = () =>
    tabs.find(
      (tab) => "#" + tab.getAttribute("aria-controls") === location.hash
    );
  const activeTab = () =>
    tabs.find((tab) => tab.getAttribute("aria-selected") === "true");
  const graphLink = "a[data-stage], a[data-setting], a[data-option-for]";
  const flowControl = graphLink + ", a[data-toggle], a[data-mode]";
  form.addEventListener("keydown", (event) => {
    const toggle = event.target.closest("a[data-toggle]");
    if (toggle && event.key === " ") {
      event.preventDefault();
      if (!event.repeat) toggle.click();
    }
  });
  const scrollOffsets = new Map();

  // Leave room to pan in either direction, even when all nodes fit.
  const panMargin = 480;
  viewport.style.setProperty("--pan-margin", panMargin + "px");
  let lastPan = { left: 0, top: 0 };
  let panReady = false;
  function readPan() {
    if (panReady && viewport.clientWidth) {
      lastPan = {
        left: viewport.scrollLeft - panMargin,
        top: viewport.scrollTop - panMargin,
      };
    }
    return lastPan;
  }
  function moveToPan(left, top) {
    lastPan = { left, top };
    if (viewport.clientWidth) {
      viewport.scrollTo(panMargin + left, panMargin + top);
      panReady = true;
    }
  }

  function showPane(name) {
    const pan = readPan();
    document.body.dataset.pane = name;
    moveToPan(pan.left, pan.top);
    for (const button of picker.querySelectorAll("button")) {
      button.setAttribute("aria-pressed", String(button.dataset.pane === name));
    }
  }
  function showTab(selected) {
    const current = activeTab();
    if (current) scrollOffsets.set(current.id, transcript.scrollTop);
    for (const tab of tabs) {
      const active = tab === selected;
      tab.setAttribute("aria-selected", String(active));
      tab.tabIndex = active ? 0 : -1;
      document.getElementById(tab.getAttribute("aria-controls")).hidden =
        !active;
    }
    transcript.scrollTop = scrollOffsets.get(selected.id) || 0;
  }
  picker.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-pane]");
    if (button) showPane(button.dataset.pane);
  });
  picker.hidden = false;
  function selectTab(tab) {
    showTab(tab);
    // Keep copied and reloaded URLs on the same inspector tab.
    const url = new URL(location.href);
    url.hash = tab.getAttribute("aria-controls");
    history.replaceState(history.state, "", url);
  }
  tabs.forEach((tab, index) => {
    tab.addEventListener("click", () => selectTab(tab));
    tab.addEventListener("keydown", (event) => {
      const next = {
        ArrowRight: (index + 1) % tabs.length,
        ArrowLeft: (index + tabs.length - 1) % tabs.length,
        Home: 0,
        End: tabs.length - 1,
      }[event.key];
      if (next === undefined) return;
      event.preventDefault();
      tabs[next].focus();
      selectTab(tabs[next]);
    });
  });
  function followHash() {
    const tab = linkedTab();
    if (tab) {
      showPane("history");
      showTab(tab);
      tab.focus({ preventScroll: true });
    }
  }
  window.addEventListener("hashchange", followHash);

  // The viewport scrolls natively for touch, trackpads, and keyboard users.
  let zoom = 1;
  let widthFit = true;
  function setZoom(value) {
    zoom = Math.min(2, Math.max(0.15, value));
    graph.style.setProperty("--graph-zoom", zoom);
    toolbar.querySelector('[data-zoom="out"]').disabled = zoom <= 0.25;
    toolbar.querySelector('[data-zoom="in"]').disabled = zoom >= 2;
  }
  function fitWidth() {
    if (!viewport.clientWidth) return;
    const minimum = matchMedia("(max-width: 690px)").matches ? 1 : 0.9;
    setZoom(
      Math.max(minimum, Math.min(1, viewport.clientWidth / graph.offsetWidth))
    );
  }
  toolbar.querySelector('[aria-label="Graph zoom"]').hidden = false;
  new ResizeObserver(() => {
    if (widthFit) fitWidth();
  }).observe(viewport);
  toolbar.addEventListener("click", (event) => {
    const action = event.target.closest("[data-zoom]")?.dataset.zoom;
    if (!action) return;
    widthFit = false;
    if (action === "fit") {
      setZoom(
        Math.min(
          1,
          viewport.clientWidth / graph.offsetWidth,
          viewport.clientHeight / graph.offsetHeight
        )
      );
      moveToPan(0, 0);
      return;
    }
    const before = graph.getBoundingClientRect();
    const bounds = viewport.getBoundingClientRect();
    const x = bounds.left + viewport.clientWidth / 2;
    const y = bounds.top + viewport.clientHeight / 2;
    const centerX = (x - before.left) / zoom;
    const centerY = (y - before.top) / zoom;
    setZoom(Math.max(0.25, zoom + (action === "in" ? 0.25 : -0.25)));
    const after = graph.getBoundingClientRect();
    viewport.scrollBy(
      after.left + centerX * zoom - x,
      after.top + centerY * zoom - y
    );
  });
  let drag;
  viewport.addEventListener("dragstart", (event) => event.preventDefault());
  viewport.addEventListener("pointerdown", (event) => {
    // Touch panning uses native scrolling and retains momentum.
    if (!event.isPrimary || event.pointerType === "touch" || event.button !== 0)
      return;
    drag = {
      id: event.pointerId,
      x: event.clientX,
      y: event.clientY,
      left: viewport.scrollLeft,
      top: viewport.scrollTop,
    };
  });
  window.addEventListener("pointermove", (event) => {
    if (event.pointerId !== drag?.id) return;
    const dx = event.clientX - drag.x;
    const dy = event.clientY - drag.y;
    if (!viewport.hasPointerCapture(drag.id)) {
      if (Math.hypot(dx, dy) < 5) return;
      // Capture only a real drag. A simple press and release still clicks the link.
      viewport.setPointerCapture(drag.id);
      viewport.classList.add("dragging");
    }
    viewport.scrollTo(drag.left - dx, drag.top - dy);
  });
  function finishDrag(event) {
    if (event.pointerId !== drag?.id) return;
    drag = null;
    viewport.classList.remove("dragging");
  }
  window.addEventListener("pointerup", finishDrag);
  window.addEventListener("pointercancel", finishDrag);
  viewport.addEventListener("lostpointercapture", finishDrag);

  const railSelectors = [
    ".stage-rail",
    ".setting-rail",
    "[data-options-for]:not([hidden])",
  ];
  function selectedNode(column) {
    const rail = graph.querySelector(railSelectors[column]);
    return rail?.querySelector('[aria-current], [aria-expanded="true"]');
  }
  graph.addEventListener("keydown", (event) => {
    const node = event.target.closest(graphLink);
    if (
      !node ||
      event.altKey ||
      event.ctrlKey ||
      event.metaKey ||
      event.shiftKey
    )
      return;
    const column = railSelectors.findIndex((selector) =>
      node.closest(selector)
    );
    const siblings = Array.from(
      node.closest(railSelectors[column]).querySelectorAll(graphLink)
    );
    const index = siblings.indexOf(node);
    let destination;
    switch (event.key) {
      case "ArrowUp":
        destination = siblings[index - 1];
        break;
      case "ArrowDown":
        destination = siblings[index + 1];
        break;
      case "ArrowLeft":
        destination = column > 0 && selectedNode(column - 1);
        break;
      case "ArrowRight":
        destination = column < 2 && selectedNode(column + 1);
        break;
      default:
        return;
    }
    event.preventDefault();
    if (destination) destination.focus();
  });

  function graphFocus(link) {
    if (!link) return null;
    const { stage, setting, optionFor, value, toggle, mode } = link.dataset;
    if (mode !== undefined) return `a[data-mode="${CSS.escape(mode)}"]`;
    if (toggle !== undefined) return `a[data-toggle="${CSS.escape(toggle)}"]`;
    if (stage !== undefined) return `a[data-stage="${CSS.escape(stage)}"]`;
    if (setting !== undefined)
      return `a[data-setting="${CSS.escape(setting)}"]`;
    return `a[data-option-for="${CSS.escape(optionFor)}"][data-value="${CSS.escape(value)}"]`;
  }
  function state() {
    return {
      pane: document.body.dataset.pane,
      tab: activeTab().id,
      graph: {
        zoom,
        widthFit,
        ...readPan(),
      },
      scroll: transcript.scrollTop,
      messages: messages.map(({ dataset, open }) => ({
        key: dataset.key,
        role: dataset.role,
        open,
      })),
      sections: Object.fromEntries(
        sections.map(({ dataset, open }) => [dataset.section, open])
      ),
      focus: graphFocus(document.activeElement?.closest(flowControl)),
    };
  }
  function restoreDetails(saved) {
    const previous = saved.messages.slice();
    let pending = messages;
    for (const field of ["key", "role"]) {
      pending = pending.filter((message) => {
        const index = previous.findIndex(
          (entry) => entry[field] === message.dataset[field]
        );
        if (index < 0) return true;
        message.open = previous.splice(index, 1)[0].open;
        return false;
      });
    }
    for (const section of sections) {
      const open = saved.sections[section.dataset.section];
      if (typeof open === "boolean") section.open = open;
    }
  }
  function saveEntry() {
    history.replaceState({ ...history.state, workspace: state() }, "");
  }
  window.addEventListener("pagehide", saveEntry);
  function rememberNavigation(url, focus, resetInspection = false) {
    const next = state();
    if (resetInspection) {
      next.tab = "tab-messages";
      next.scroll = 0;
      next.messages = null;
    }
    next.focus = focus;
    sessionStorage.setItem(stateKey, JSON.stringify({ href: url.href, next }));
  }
  form.addEventListener("click", (event) => {
    const link = event.target.closest("a[href]");
    if (
      !link ||
      event.defaultPrevented ||
      event.button ||
      event.ctrlKey ||
      event.metaKey ||
      event.shiftKey ||
      event.altKey ||
      link.target
    )
      return;
    const url = new URL(link.href);
    const isStage = link.hasAttribute("data-stage");
    rememberNavigation(
      url,
      graphFocus(link.closest(flowControl)),
      isStage || link.closest("#sample-paths")
    );
  });
  form.addEventListener("submit", (event) => {
    const button = event.submitter;
    const url = new URL(form.action || location.href);
    url.hash = "";
    url.search = new URLSearchParams(new FormData(form, button)).toString();
    rememberNavigation(url, "view");
  });

  const pending = JSON.parse(sessionStorage.getItem(stateKey) || "null");
  sessionStorage.removeItem(stateKey);
  const samePage = history.state?.workspace;
  const saved =
    samePage || (pending?.href === location.href ? pending.next : null);
  showPane(saved?.pane || "flow");
  if (saved) {
    const tab = tabs.find((tab) => tab.id === saved.tab);
    if (tab) showTab(tab);
    if (saved.messages) restoreDetails(saved);
    transcript.scrollTop = saved.scroll;
    widthFit = saved.graph.widthFit;
    if (widthFit) fitWidth();
    else setZoom(saved.graph.zoom);
    moveToPan(saved.graph.left, saved.graph.top);
    const focus =
      saved.focus === "view"
        ? form.querySelector('.view-switch [aria-pressed="true"]')
        : saved.focus && form.querySelector(saved.focus);
    if (focus) {
      focus.focus({ preventScroll: true });
      if (graph.contains(focus) && !samePage) {
        const reveal = focus.hasAttribute("data-setting")
          ? selectedNode(2)
          : focus;
        reveal?.scrollIntoView({ block: "nearest", inline: "nearest" });
      }
    }
  } else {
    fitWidth();
    if (new URL(location.href).searchParams.has("setting"))
      selectedNode(2)?.scrollIntoView({ block: "nearest", inline: "nearest" });
  }
  if (!samePage) followHash();

  const copy = document.getElementById("copy-link");
  const status = document.getElementById("copy-status");
  let reset;
  copy.addEventListener("click", async () => {
    const url = new URL(copy.dataset.path, location.href);
    const setting = graph.querySelector('[data-setting][aria-expanded="true"]');
    if (setting) url.searchParams.set("setting", setting.dataset.setting);
    const panel = activeTab().getAttribute("aria-controls");
    if (panel !== "messages" || document.body.dataset.pane === "history")
      url.hash = panel;
    try {
      await navigator.clipboard.writeText(url.href);
      copy.textContent = "Link copied";
      status.textContent = "Path link copied.";
    } catch {
      window.prompt("Copy this path link", url.href);
    }
    clearTimeout(reset);
    reset = setTimeout(() => {
      copy.textContent = "Copy path link";
      status.textContent = "";
    }, 1800);
  });
  const toggle = document.getElementById("toggle-messages");
  if (toggle) {
    const updateLabel = () => {
      toggle.textContent = messages.every((message) => message.open)
        ? "Collapse all"
        : "Expand all";
    };
    toggle.addEventListener("click", () => {
      const open = messages.some((message) => !message.open);
      messages.forEach((message) => {
        message.open = open;
      });
      updateLabel();
    });
    messages.forEach((message) =>
      message.addEventListener("toggle", updateLabel)
    );
    updateLabel();
  }

  const search = document.getElementById("tool-filter");
  search?.addEventListener("keydown", (event) => {
    if (event.key === "Enter") event.preventDefault();
  });
  search?.addEventListener("input", () => {
    const query = search.value.toLowerCase().trim();
    const tools = document.getElementById("tools");
    for (const schema of tools.querySelectorAll(".schema")) {
      schema.hidden = !schema.dataset.toolName.toLowerCase().includes(query);
    }
    for (const group of tools.querySelectorAll(".function-group")) {
      group.hidden = !group.querySelector(".schema:not([hidden])");
      if (query) group.open = true;
    }
    const hideDirect = !tools.querySelector(":scope > .schema:not([hidden])");
    document.getElementById("direct-heading").hidden = hideDirect;
    document.getElementById("direct-note").hidden = hideDirect;
    document.getElementById("no-tool-matches").hidden = !!tools.querySelector(
      ".schema:not([hidden])"
    );
  });
})();
