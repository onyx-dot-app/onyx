/**
 * The script that runs in a visual's frame before the visual's own code: a
 * function of the initial `WidgetTheme`. It talks to the chat page only by
 * `postMessage`, in the messages `parseWidgetMessage` reads:
 *
 * - `ready` once the document has loaded, `size {height}` as its content
 *   resizes, `error {message}` for an uncaught error or rejection, and
 *   `prompt {text}` from `window.onyx.sendPrompt`;
 * - from the page, `theme {mode, variables}` sets the variables on `:root`
 *   and `data-theme`, then calls the `window.onyx.onThemeChange` callbacks.
 *
 * It removes WebRTC, which the frame's `connect-src` does not cover.
 */
export const WIDGET_BRIDGE_SCRIPT = `function (initialTheme) {
  "use strict";
  var theme = initialTheme;
  var root = document.documentElement;
  var callbacks = [];
  ["RTCPeerConnection", "webkitRTCPeerConnection", "RTCDataChannel"].forEach(
    function (name) {
      try {
        delete window[name];
      } catch (error) {}
    }
  );
  function post(message) {
    window.parent.postMessage(message, "*");
  }
  function report(error) {
    var message =
      error && typeof error.message === "string" ? error.message : String(error);
    post({ type: "error", message: message.slice(0, 1000) });
  }
  function size() {
    var body = document.body;
    if (!body) return;
    post({
      type: "size",
      height: Math.ceil(Math.max(body.scrollHeight, body.getBoundingClientRect().height))
    });
  }
  window.addEventListener("error", function (event) {
    report(event.error || event.message);
  });
  window.addEventListener("unhandledrejection", function (event) {
    report(event.reason);
  });
  window.addEventListener("message", function (event) {
    var data = event.data;
    if (
      event.source !== window.parent ||
      !data ||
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
    callbacks.slice().forEach(function (callback) {
      try {
        callback(theme);
      } catch (error) {
        report(error);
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
      sendPrompt: function (text) {
        post({ type: "prompt", text: String(text) });
      }
    })
  });
  document.addEventListener("DOMContentLoaded", function () {
    post({ type: "ready" });
    size();
    new ResizeObserver(size).observe(document.body);
  });
}`;
