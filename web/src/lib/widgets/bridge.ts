/**
 * The script that runs in a visual's frame before the visual's own code: a
 * function of `{theme, secret}`. It talks to the chat page only by
 * `postMessage`, in the messages `parseWidgetMessage` reads. Each carries
 * the per-frame `secret`, which only this script holds: it keeps it and the
 * chat page's window in its closure and removes its own element, so a page
 * that the frame navigates to cannot speak for the visual.
 *
 * - To the page: `ready` once the document has loaded, `size {height}` as
 *   the content resizes, `alive` every second, `leaving` when the document
 *   unloads, `error` for an uncaught error or rejection, and
 *   `prompt {text}` from `window.onyx.sendPrompt`.
 * - From the page, accepted only from the window that was its parent when
 *   the script ran: `theme {mode, variables}` sets the variables on `:root`
 *   and calls the `window.onyx.onThemeChange` callbacks; `render {code,
 *   final}` morphs the body to `code`, which a document built without the
 *   visual's code receives while the model writes it. New elements fade in.
 *   The final render then runs the scripts once, in document order.
 *
 * It removes WebRTC, which the frame's `connect-src` does not cover.
 */
export const WIDGET_BRIDGE_SCRIPT = `function (init) {
  "use strict";
  var secret = init.secret;
  var theme = init.theme;
  var parentWindow = window.parent;
  var root = document.documentElement;
  var morph = window.morphdom;
  var callbacks = [];
  var lastHeight = -1;
  var loaded = false;
  var rendered = false;
  var left = false;
  if (document.currentScript) document.currentScript.remove();
  ["RTCPeerConnection", "webkitRTCPeerConnection", "RTCDataChannel"].forEach(
    function (name) {
      try {
        delete window[name];
      } catch (error) {}
    }
  );
  // The diagram arrowhead that \`.edge\` paths use, outside the body that
  // renders replace.
  var defs = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  defs.setAttribute("aria-hidden", "true");
  defs.setAttribute("width", "0");
  defs.setAttribute("height", "0");
  defs.style.position = "absolute";
  defs.innerHTML =
    '<marker id="onyx-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="9" markerHeight="9" markerUnits="userSpaceOnUse" orient="auto-start-reverse">' +
    '<path d="M2 1.5L9 5L2 8.5" fill="none" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></marker>';
  root.appendChild(defs);
  // A canvas paints a CSS variable or color-mix() as black: each colour that
  // a canvas takes resolves through a probe element first, once per theme.
  var colorCache = {};
  var colorProbe = document.createElement("i");
  colorProbe.style.display = "none";
  root.appendChild(colorProbe);
  function resolveColor(value) {
    if (typeof value !== "string" || !/var\\(|color-mix\\(/.test(value)) return value;
    if (!colorCache[value]) {
      colorProbe.style.color = "";
      colorProbe.style.color = value;
      colorCache[value] = getComputedStyle(colorProbe).color;
    }
    return colorCache[value];
  }
  // Absent only where nothing draws, such as a test document.
  if (window.CanvasRenderingContext2D && window.CanvasGradient) {
    ["fillStyle", "strokeStyle", "shadowColor"].forEach(function (name) {
      var property = Object.getOwnPropertyDescriptor(
        CanvasRenderingContext2D.prototype,
        name
      );
      if (!property || !property.set) return;
      Object.defineProperty(CanvasRenderingContext2D.prototype, name, {
        configurable: true,
        get: property.get,
        set: function (value) {
          property.set.call(this, resolveColor(value));
        }
      });
    });
    var addColorStop = CanvasGradient.prototype.addColorStop;
    CanvasGradient.prototype.addColorStop = function (offset, color) {
      return addColorStop.call(this, offset, resolveColor(color));
    };
  }
  // Each message is a literal, so no setter that the visual defines can
  // read the secret.
  function post(message) {
    parentWindow.postMessage(message, "*");
  }
  function size() {
    var body = document.body;
    if (!body) return;
    var height = Math.ceil(
      Math.max(body.scrollHeight, body.getBoundingClientRect().height)
    );
    if (height === lastHeight) return;
    lastHeight = height;
    post({ secret: secret, type: "size", height: height });
  }
  // A diagram node's texts sit centered in its box, as one block: the frame
  // owns this layout, so a box that moved keeps its name and note inside it.
  function layoutNodes() {
    document.querySelectorAll(".node").forEach(function (node) {
      var rect = node.querySelector(":scope > rect");
      var texts = node.querySelectorAll(":scope > text");
      if (!rect || texts.length === 0) return;
      var number = function (name) {
        return parseFloat(rect.getAttribute(name));
      };
      var box = {
        x: number("x"),
        y: number("y"),
        width: number("width"),
        height: number("height")
      };
      if (!(box.width > 0 && box.height > 0)) box = rect.getBBox();
      var centerX = (box.x || 0) + box.width / 2;
      var centerY = (box.y || 0) + box.height / 2;
      // A transform on the rect itself moves it within the group.
      var own = rect.transform && rect.transform.baseVal.consolidate();
      if (own) {
        var m = own.matrix;
        var x = centerX;
        centerX = m.a * x + m.c * centerY + m.e;
        centerY = m.b * x + m.d * centerY + m.f;
      }
      // Lines step by 0.7 of the two font sizes: 14px and 12px put the name
      // and the note 9px above and below the center.
      var sizes = Array.prototype.map.call(texts, function (text, index) {
        return parseFloat(getComputedStyle(text).fontSize) || (index === 0 ? 14 : 12);
      });
      var steps = sizes.slice(1).map(function (size, index) {
        return (sizes[index] + size) * 0.35;
      });
      var y =
        centerY -
        steps.reduce(function (sum, step) {
          return sum + step;
        }, 0);
      texts.forEach(function (text, index) {
        if (index > 0) y += 2 * steps[index - 1];
        text.setAttribute("x", String(centerX));
        text.setAttribute("y", String(y));
      });
    });
  }
  function leave() {
    if (left) return;
    left = true;
    post({ secret: secret, type: "leaving" });
  }
  function runScripts() {
    var scripts = Array.prototype.slice.call(document.body.querySelectorAll("script"));
    var index = 0;
    (function next() {
      while (index < scripts.length) {
        var inert = scripts[index++];
        var script = document.createElement("script");
        Array.prototype.forEach.call(inert.attributes, function (attribute) {
          script.setAttribute(attribute.name, attribute.value);
        });
        script.text = inert.text;
        if (inert.hasAttribute("src")) {
          script.onload = script.onerror = next;
          inert.replaceWith(script);
          return;
        }
        inert.replaceWith(script);
      }
      document.dispatchEvent(new Event("DOMContentLoaded", { bubbles: true }));
      window.dispatchEvent(new Event("load"));
      layoutNodes();
      size();
    })();
  }
  function render(code, final) {
    var next = new DOMParser().parseFromString(
      "<!DOCTYPE html><body>" + code + "</body>",
      "text/html"
    ).body;
    // Inline handlers bind only on the final render, with the scripts.
    if (!final)
      next.querySelectorAll("*").forEach(function (element) {
        Array.prototype.slice.call(element.attributes).forEach(function (attribute) {
          if (/^on/i.test(attribute.name)) element.removeAttribute(attribute.name);
        });
      });
    var added = [];
    morph(document.body, next, {
      childrenOnly: true,
      onBeforeElUpdated: function (from, to) {
        return !from.isEqualNode(to);
      },
      onNodeAdded: function (node) {
        if (node.nodeType === 1 && added.indexOf(node.parentNode) < 0)
          added.push(node);
        return node;
      }
    });
    if (!matchMedia("(prefers-reduced-motion: reduce)").matches)
      added.forEach(function (node) {
        if (node.animate && node.tagName !== "SCRIPT" && node.tagName !== "STYLE")
          node.animate([{ opacity: 0 }, { opacity: 1 }], {
            duration: 240,
            easing: "ease-out"
          });
      });
    layoutNodes();
    size();
    if (final) {
      rendered = true;
      runScripts();
    }
  }
  var chartLibraries = [];
  // The colours that the bridge gave each dataset, until the visual sets its own.
  var seriesColors = new WeakMap();
  var tables = new WeakMap();
  // The view each card shows, so a chart that the visual rebuilds keeps it.
  var cardViews = new WeakMap();
  var toggleOwners = new WeakMap();
  var pixel = null;
  function seriesColor(index) {
    return "var(--color-series-" + ((index % 8) + 1) + ")";
  }
  // Chart.js darkens a hover colour from rgba, so the colour resolves first.
  function hoverColor(Chart, value) {
    if (typeof value !== "string") return value;
    pixel = pixel || document.createElement("canvas").getContext("2d");
    pixel.clearRect(0, 0, 1, 1);
    pixel.fillStyle = value;
    pixel.fillRect(0, 0, 1, 1);
    var rgba = pixel.getImageData(0, 0, 1, 1).data;
    return Chart.helpers
      .color("rgba(" + rgba[0] + "," + rgba[1] + "," + rgba[2] + "," + rgba[3] / 255 + ")")
      .saturate(0.5)
      .darken(0.1)
      .hexString();
  }
  function fillTable(chart) {
    var view = tables.get(chart);
    var labels = chart.data.labels || [];
    var cell = function (tag, text) {
      var element = document.createElement(tag);
      element.textContent = text;
      return element;
    };
    var head = document.createElement("tr");
    head.appendChild(cell("th", "Category"));
    chart.data.datasets.forEach(function (dataset) {
      head.appendChild(cell("th", dataset.label || ""));
    });
    var table = document.createElement("table");
    table.appendChild(document.createElement("thead")).appendChild(head);
    var body = table.appendChild(document.createElement("tbody"));
    labels.forEach(function (label, row) {
      var line = body.appendChild(document.createElement("tr"));
      line.appendChild(cell("td", String(label)));
      chart.data.datasets.forEach(function (dataset, index) {
        // The tooltip's text for the point, for every data shape.
        line.appendChild(
          cell(
            "td",
            dataset.data[row] == null
              ? ""
              : chart.getDatasetMeta(index).controller.getLabelAndValue(row).value
          )
        );
      });
    });
    view.table.replaceChildren(table);
    var legend = chart.legend;
    view.table.style.height =
      legend && legend.options.display && legend.options.position === "bottom"
        ? legend.top + "px"
        : "100%";
  }
  function removeTableView(chart) {
    var view = tables.get(chart);
    if (!view) return;
    view.toggle.remove();
    view.table.remove();
    tables.delete(chart);
  }
  // A chart in a card gets a chart and table switch at the card's top right.
  // The switch belongs to the card's live chart: a chart that the visual
  // destroys, or whose canvas it replaced, gives it up to the next.
  function addTableView(chart) {
    var box = chart.canvas.parentNode;
    var card = chart.canvas.closest(".card");
    var labels = chart.data.labels;
    if (
      !card ||
      !box ||
      box === card ||
      !labels ||
      labels.length === 0 ||
      labels.length > 40
    )
      return;
    var current = card.querySelector(".onyx-view-toggle");
    if (current) {
      var owner = toggleOwners.get(current);
      if (owner && owner.canvas.isConnected) return;
      if (owner) removeTableView(owner);
      current.remove();
    }
    var showsTable = cardViews.get(card) === "table";
    var toggle = document.createElement("div");
    toggle.className = "onyx-view-toggle";
    toggle.setAttribute("role", "group");
    toggle.innerHTML =
      '<button type="button" aria-label="Chart" aria-pressed="true"><svg viewBox="0 0 16 16" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linecap="round" stroke-linejoin="round"><path d="M2 2v12h12"/><path d="M4.5 10.5l3-3.5 2 2 4-4.5"/></svg></button>' +
      '<button type="button" aria-label="Table" aria-pressed="false"><svg viewBox="0 0 16 16" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.3"><rect x="2" y="2.5" width="12" height="11" rx="1.5"/><path d="M2 6h12M2 9.5h12M6 2.5v11"/></svg></button>';
    var table = document.createElement("div");
    table.className = "onyx-chart-table";
    var show = function (showTable) {
      toggle.firstChild.setAttribute("aria-pressed", String(!showTable));
      toggle.lastChild.setAttribute("aria-pressed", String(showTable));
      table.hidden = !showTable;
      cardViews.set(card, showTable ? "table" : "chart");
    };
    show(showsTable);
    tables.set(chart, { table: table, toggle: toggle });
    toggleOwners.set(toggle, chart);
    toggle.addEventListener("click", function (event) {
      var button = event.target.closest("button");
      if (!button) return;
      show(button === toggle.lastChild);
      if (!table.hidden) fillTable(chart);
    });
    card.classList.add("onyx-has-toggle");
    card.insertBefore(toggle, card.firstChild);
    box.appendChild(table);
  }
  function applyChartTheme(Chart) {
    Chart = Chart || window.Chart;
    if (!Chart || chartLibraries.indexOf(Chart) >= 0) return;
    chartLibraries.push(Chart);
    // Colours are CSS strings that resolve as the canvas paints, so a theme
    // change needs only a redraw.
    var d = Chart.defaults;
    d.font.family = theme.variables["--font-sans"] || d.font.family;
    d.font.size = 12;
    d.color = "var(--color-text-muted)";
    d.borderColor = "var(--color-border)";
    d.hoverBackgroundColor = function (context, options) {
      return hoverColor(Chart, options.backgroundColor);
    };
    d.hoverBorderColor = function (context, options) {
      return hoverColor(Chart, options.borderColor);
    };
    d.maintainAspectRatio = false;
    d.elements.bar.borderRadius = 4;
    d.datasets.bar.maxBarThickness = 20;
    d.elements.line.borderWidth = 2;
    d.elements.point.radius = 0;
    d.elements.point.hoverRadius = 4;
    d.elements.point.hitRadius = 8;
    d.elements.arc.borderColor = "var(--color-background)";
    d.elements.arc.borderWidth = 2;
    d.scale.grid.color = "var(--color-border)";
    d.scale.grid.drawTicks = false;
    d.scale.border.display = false;
    d.scale.ticks.padding = 8;
    d.scales.linear.ticks.maxTicksLimit = 6;
    // Bars and lines along categories stand on a baseline, without vertical
    // grid lines.
    d.scales.category.grid = { display: false };
    d.scales.category.border = { display: true, color: "var(--color-series-muted)" };
    d.scales.category.ticks.maxRotation = 0;
    d.plugins.legend.position = "bottom";
    d.plugins.legend.align = "start";
    d.plugins.legend.labels.usePointStyle = false;
    d.plugins.legend.labels.useBorderRadius = true;
    d.plugins.legend.labels.borderRadius = 2;
    d.plugins.legend.labels.boxWidth = 10;
    d.plugins.legend.labels.boxHeight = 10;
    d.plugins.legend.labels.padding = 16;
    d.plugins.legend.labels.font = { size: 13 };
    var legendLabels = d.plugins.legend.labels.generateLabels;
    // Line datasets show a solid swatch, not their translucent fill.
    d.plugins.legend.labels.generateLabels = function (chart) {
      return legendLabels(chart).map(function (item) {
        var dataset = chart.data.datasets[item.datasetIndex];
        if (/^(line|radar)$/.test((dataset && dataset.type) || chart.config.type))
          item.fillStyle = item.strokeStyle;
        item.lineWidth = 0;
        return item;
      });
    };
    d.plugins.tooltip.backgroundColor = "var(--color-text)";
    d.plugins.tooltip.titleColor = "var(--color-background)";
    d.plugins.tooltip.bodyColor = "var(--color-background)";
    d.plugins.tooltip.padding = 8;
    d.plugins.tooltip.cornerRadius = 8;
    d.plugins.tooltip.boxPadding = 4;
    Chart.register({
      id: "onyxTable",
      afterInit: addTableView,
      afterUpdate: function (chart) {
        var view = tables.get(chart);
        if (view && !view.table.hidden) fillTable(chart);
      },
      afterDestroy: removeTableView
    });
    // Datasets without colours of their own take the series colours.
    Chart.register({
      id: "onyxSeries",
      beforeUpdate: function (chart) {
        var slices = /^(pie|doughnut|polarArea)$/.test(chart.config.type);
        chart.data.datasets.forEach(function (dataset, index) {
          var given = seriesColors.get(dataset);
          if (
            given
              ? dataset.backgroundColor !== given.background ||
                dataset.borderColor !== given.border
              : dataset.backgroundColor || dataset.borderColor
          ) {
            seriesColors.delete(dataset);
            return;
          }
          var background = /^(line|radar)$/.test(
            dataset.type || chart.config.type
          )
            ? "color-mix(in srgb, " + seriesColor(index) + " 14%, transparent)"
            : slices
              ? dataset.data.map(function (_, slice) {
                  return seriesColor(slice);
                })
              : seriesColor(index);
          var border = slices ? "var(--color-background)" : seriesColor(index);
          dataset.backgroundColor = background;
          dataset.borderColor = border;
          seriesColors.set(dataset, { background: background, border: border });
        });
      }
    });
  }
  window.addEventListener("error", function () {
    post({ secret: secret, type: "error" });
  });
  window.addEventListener("unhandledrejection", function () {
    post({ secret: secret, type: "error" });
  });
  // Capture listeners added first run before any that the visual adds,
  // which cannot stop them.
  window.addEventListener("pagehide", leave, true);
  window.addEventListener("beforeunload", leave, true);
  window.addEventListener("message", function (event) {
    var data = event.data;
    if (event.source !== parentWindow || !data) return;
    if (
      data.type === "render" &&
      !rendered &&
      typeof data.code === "string" &&
      typeof data.final === "boolean"
    ) {
      // Without the morph library, the visual cannot draw: say so once.
      if (!morph) {
        rendered = true;
        post({ secret: secret, type: "error" });
        return;
      }
      render(data.code, data.final);
      return;
    }
    if (
      data.type !== "theme" ||
      (data.mode !== "light" && data.mode !== "dark") ||
      !data.variables ||
      typeof data.variables !== "object"
    )
      return;
    var variables = {};
    Object.keys(data.variables).forEach(function (name) {
      if (typeof data.variables[name] !== "string") return;
      variables[name] = data.variables[name];
      root.style.setProperty(name, data.variables[name]);
    });
    root.style.colorScheme = data.mode;
    root.setAttribute("data-theme", data.mode);
    theme = { mode: data.mode, variables: variables };
    colorCache = {};
    chartLibraries.forEach(function (Chart) {
      Object.keys(Chart.instances).forEach(function (id) {
        Chart.instances[id].update();
      });
    });
    callbacks.slice().forEach(function (callback) {
      try {
        callback({ mode: theme.mode, variables: Object.assign({}, variables) });
      } catch (error) {
        post({ secret: secret, type: "error" });
      }
    });
  });
  Object.defineProperty(window, "onyx", {
    value: Object.freeze({
      get theme() {
        return { mode: theme.mode, variables: Object.assign({}, theme.variables) };
      },
      onThemeChange: function (callback) {
        if (typeof callback === "function") callbacks.push(callback);
      },
      applyChartTheme: applyChartTheme,
      sendPrompt: function (text) {
        post({ secret: secret, type: "prompt", text: String(text) });
      }
    })
  });
  setInterval(function () {
    post({ secret: secret, type: "alive" });
  }, 1000);
  document.addEventListener("DOMContentLoaded", function () {
    if (loaded) return;
    loaded = true;
    post({ secret: secret, type: "ready" });
    layoutNodes();
    size();
    new ResizeObserver(size).observe(document.body);
  });
}`;
