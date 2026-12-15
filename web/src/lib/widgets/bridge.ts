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
  function fillRange(input) {
    if (!input || input.type !== "range") return;
    var min = input.min === "" ? 0 : Number(input.min);
    var max = input.max === "" ? 100 : Number(input.max);
    var share = max > min ? ((Number(input.value) - min) / (max - min)) * 100 : 0;
    input.style.setProperty("--onyx-range-fill", share + "%");
  }
  function fillRanges() {
    document.querySelectorAll('input[type="range"]').forEach(fillRange);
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
      fillRanges();
      size();
    })();
  }
  function render(code, final) {
    var next = new DOMParser().parseFromString(
      "<!DOCTYPE html><body>" + code + "</body>",
      "text/html"
    ).body;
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
    fillRanges();
    size();
    if (final) {
      rendered = true;
      runScripts();
    }
  }
  var chartLibraries = [];
  var seriesDatasets = new WeakSet();
  function seriesColor(index) {
    return theme.variables["--color-series-" + ((index % 8) + 1)] || "";
  }
  function themeChart(Chart) {
    var v = theme.variables;
    var d = Chart.defaults;
    d.font.family = v["--font-sans"];
    d.font.size = 12;
    d.color = v["--color-text-muted"];
    d.borderColor = v["--color-border"];
    d.maintainAspectRatio = false;
    d.elements.bar.borderRadius = 4;
    d.datasets.bar.maxBarThickness = 40;
    d.elements.line.borderWidth = 2;
    d.elements.point.radius = 0;
    d.elements.point.hoverRadius = 4;
    d.elements.point.hitRadius = 8;
    d.elements.arc.borderColor = v["--color-background"];
    d.elements.arc.borderWidth = 2;
    d.scale.grid.color = v["--color-border"];
    d.scale.grid.drawTicks = false;
    d.scale.border.display = false;
    d.scale.ticks.padding = 8;
    // Bars and lines along categories read without vertical grid lines.
    if (d.scales.category) d.scales.category.grid = { display: false };
    d.plugins.legend.labels.usePointStyle = true;
    d.plugins.legend.labels.boxWidth = 8;
    d.plugins.legend.labels.boxHeight = 8;
    d.plugins.legend.labels.padding = 16;
    d.plugins.tooltip.backgroundColor = v["--color-text"];
    d.plugins.tooltip.titleColor = v["--color-background"];
    d.plugins.tooltip.bodyColor = v["--color-background"];
    d.plugins.tooltip.padding = 8;
    d.plugins.tooltip.cornerRadius = 8;
    d.plugins.tooltip.boxPadding = 4;
    d.plugins.tooltip.usePointStyle = true;
  }
  function applyChartTheme(Chart) {
    Chart = Chart || window.Chart;
    if (!Chart || chartLibraries.indexOf(Chart) >= 0) return;
    chartLibraries.push(Chart);
    themeChart(Chart);
    // Datasets without colours of their own take the series colours, again
    // on each theme change.
    Chart.register({
      id: "onyxSeries",
      beforeUpdate: function (chart) {
        var slices = /^(pie|doughnut|polarArea)$/.test(chart.config.type);
        chart.data.datasets.forEach(function (dataset, index) {
          if (
            !seriesDatasets.has(dataset) &&
            (dataset.backgroundColor || dataset.borderColor)
          )
            return;
          seriesDatasets.add(dataset);
          dataset.backgroundColor = slices
            ? dataset.data.map(function (_, slice) {
                return seriesColor(slice);
              })
            : seriesColor(index);
          dataset.borderColor = slices
            ? theme.variables["--color-background"]
            : seriesColor(index);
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
  document.addEventListener("input", function (event) {
    fillRange(event.target);
  }, true);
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
    chartLibraries.forEach(function (Chart) {
      themeChart(Chart);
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
    fillRanges();
    size();
    new ResizeObserver(size).observe(document.body);
  });
}`;
