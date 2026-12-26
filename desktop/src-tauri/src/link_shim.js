// Injected into the main window and its popups (the server's web UI). WebKit
// in this app does not open `<a target="_blank">` links on its own, while
// `window.open` works, so a plain left click on such a link calls it. The
// shell then decides where the link opens (a popup for server pages, the
// browser for others). A navigation to an outside page opens nothing, so a
// plain click on a mail or phone link, or in the main window on a link to
// another site, opens the same way. Clicks the page handles itself are left
// alone.
(() => {
  document.addEventListener("click", (event) => {
    if (event.defaultPrevented || event.button !== 0) return;
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    const link = event.target instanceof Element ? event.target.closest("a[href]") : null;
    if (!link || link.hasAttribute("download")) return;
    const outside =
      link.protocol === "mailto:" ||
      link.protocol === "tel:" ||
      (window.__ONYX_DESKTOP__ !== undefined &&
        /^https?:$/.test(link.protocol) &&
        link.origin !== window.location.origin);
    if (link.target !== "_blank" && !outside) return;
    event.preventDefault();
    window.open(link.href, "_blank");
  });
})();
