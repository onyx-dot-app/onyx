/**
 * The script that runs in a visual's frame before the visual's own code: a
 * function of `{theme, secret}`. It talks to the chat page only by
 * `postMessage`, in the messages `parseWidgetMessage` reads. Each carries
 * the per-frame `secret`, which only this script holds: it keeps it and the
 * chat page's window in its closure. Its init script removes itself so a page
 * that the frame navigates to cannot speak for the visual.
 *
 * - To the page: `ready` once the document has loaded, `size {height}` as
 *   the content resizes, `alive` every second, `leaving` when the document
 *   unloads, `error` for an uncaught error or rejection, and
 *   `prompt {text}` from `window.onyx.sendPrompt`, once per user action
 *   in the frame. A hosted page also sends the requests of
 *   `window.onyx.data` for its saved data, each with an `id`: `listData`,
 *   `getData {name}`, and the writes `setData {name, json, revision}` and
 *   `deleteData {name, revision}`. A write takes a user action of the last
 *   five seconds in the frame: the time that a browser keeps a user
 *   activation, which the Onyx page checks. So a page can read a value and
 *   write it on one press. `window.onyx.request` sends `runRequest {name}`
 *   with an `id` of the same count: a read, so it takes no user action.
 * - From the page, accepted only from the window that was its parent when
 *   the script ran: `theme {mode, variables, reducedMotion}` sets the
 *   variables on `:root` and `data-motion`
 *   and calls the `window.onyx.onThemeChange` callbacks; `render {code,
 *   final}` morphs the body to `code`, which a document built without the
 *   visual's code receives while the model writes it. New elements fade in.
 *   The final render then runs the scripts once, in document order.
 * - To a hosted page, accepted only in an event that the browser made, from
 *   the Onyx page, which is the parent of the page's wrapper: `data {id, ok,
 *   result | error}` settles the request with that `id`. A `conflict` gives
 *   the write's user action back, counted from the answer. An error can
 *   have a `cause`, which the page's code gets on the error.
 *
 * It removes WebRTC, which the frame's `connect-src` does not cover.
 */
import {
  PAGE_DATA_NAME,
  PAGE_DATA_VALUE_MAX_CHARACTERS,
  PAGE_REQUEST_NAME,
  WIDGET_MAX_HEIGHT,
} from "@onyx-ai/shared/widgets";

export const WIDGET_BRIDGE_SCRIPT = `function (init) {
  "use strict";
  var secret = init.secret;
  var theme = init.theme;
  var parentWindow = window.parent;
  // The iOS shim looks up the handler on each call. Capture it directly,
  // and keep inherited toJSON hooks away from the authenticated payload.
  var nativePost;
  var stringify = JSON.stringify;
  var setPrototype = Object.setPrototypeOf;
  if (init.native) {
    var handler = window.webkit?.messageHandlers?.ReactNativeWebView || window.ReactNativeWebView;
    nativePost = handler.postMessage.bind(handler);
    // WebView dialogs appear outside the card, with the app's identity.
    Object.defineProperties(window, {
      alert: { value: function () {}, writable: false, configurable: false },
      confirm: { value: function () { return false; }, writable: false, configurable: false },
      prompt: { value: function () { return null; }, writable: false, configurable: false },
      print: { value: function () {}, writable: false, configurable: false }
    });
  }
  var root = document.documentElement;
  var morph = window.morphdom;
  var callbacks = [];
  var lastHeight = -1;
  var loaded = false;
  var rendered = false;
  var left = false;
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
  // A canvas paints a CSS variable, color-mix() or light-dark() as black:
  // each colour that a canvas takes resolves through a probe element first,
  // once per theme. A variable resolves where the canvas is, so a canvas in
  // a tone takes that tone's variables.
  var colorCache = new WeakMap();
  var colorProbe = document.createElement("i");
  colorProbe.style.display = "none";
  root.appendChild(colorProbe);
  function resolveColor(value, canvas) {
    if (typeof value !== "string" || !/var\\(|color-mix\\(|light-dark\\(/.test(value)) return value;
    var place = (canvas && canvas.isConnected && canvas.parentNode) || root;
    var colors = colorCache.get(place);
    if (!colors) {
      colors = {};
      colorCache.set(place, colors);
    }
    if (!colors[value]) {
      place.appendChild(colorProbe);
      colorProbe.style.color = "";
      colorProbe.style.color = value;
      colors[value] = getComputedStyle(colorProbe).color;
      root.appendChild(colorProbe);
    }
    return colors[value];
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
          property.set.call(this, resolveColor(value, this.canvas));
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
    if (nativePost) nativePost(stringify(setPrototype(message, null)));
    else parentWindow.postMessage(message, "*");
  }
  // In a narrow column, content keeps a readable size and scrolls sideways:
  // a table wider than its column, and a drawing that would shrink below the
  // scale at which a 680-unit diagram's text stays readable.
  var MIN_DRAWING_SCALE = 560 / 680;
  function layoutWidths() {
    document.body.querySelectorAll("table").forEach(function (table) {
      var parent = table.parentElement;
      if (!parent || table.closest(".onyx-chart-table")) return;
      table.classList.remove("onyx-wide");
      if (table.scrollWidth > parent.clientWidth + 1) table.classList.add("onyx-wide");
    });
    var svg = document.body.querySelector(":scope > svg:only-child");
    var box = svg && svg.viewBox && svg.viewBox.baseVal;
    if (!box || !(box.width > 0)) return;
    var least = Math.round(box.width * MIN_DRAWING_SCALE);
    svg.style.minWidth = least + "px";
    svg.classList.toggle("onyx-scrolls", document.body.clientWidth < least);
  }
  function size() {
    var body = document.body;
    if (!body) return;
    layoutWidths();
    // A hosted page fills its frame, so its height changes nothing outside.
    if (init.page) {
      root.style.overflowY = "auto";
      return;
    }
    var height = Math.ceil(
      Math.max(body.scrollHeight, body.getBoundingClientRect().height)
    );
    // The chat page grows the frame one message later: until then, content that
    // fits under the limit overflows, and only past the limit may it scroll.
    root.style.overflowY = init.native ? (init.zoom ? "auto" : "hidden") : height > ${WIDGET_MAX_HEIGHT} ? "auto" : "hidden";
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
  // Diagram layout that the frame owns: edges route around boxes, labels
  // keep clear of boxes, edges and arrowheads, and the view fits the
  // content. Edges are \`.edge\` paths and any path or line with an arrowhead;
  // boxes are \`.node\` rects and the other rects that are not a backdrop or a
  // legend key. Everything is in the SVG's own units.
  var SVG_NS = "http://www.w3.org/2000/svg";
  var BOX_MARGIN = 10;
  var LABEL_CLEARANCE = 6;
  function toSvgSpace(element, svg) {
    try {
      return svg.getCTM().inverse().multiply(element.getCTM());
    } catch (error) {
      return null;
    }
  }
  // A point in the SVG's units, in an element's own units.
  function toElementSpace(element, svg, p) {
    var matrix = toSvgSpace(element, svg);
    try {
      return matrix ? mapPoint(matrix.inverse(), p.x, p.y) : p;
    } catch (error) {
      return p;
    }
  }
  function mapPoint(matrix, x, y) {
    return matrix
      ? { x: matrix.a * x + matrix.c * y + matrix.e, y: matrix.b * x + matrix.d * y + matrix.f }
      : { x: x, y: y };
  }
  // An element's bounding box in the SVG's units.
  function boxOf(element, svg) {
    var box;
    if (element.getBBox) {
      try {
        box = element.getBBox();
      } catch (error) {}
    }
    if (!box || !(box.width > 0 || box.height > 0)) {
      if (element.tagName.toLowerCase() === "text") {
        var size = parseFloat(element.getAttribute("font-size")) || 12;
        var width = (element.textContent || "").length * size * 0.55;
        var anchor = element.getAttribute("text-anchor");
        var left = parseFloat(element.getAttribute("x")) || 0;
        if (anchor === "middle") left -= width / 2;
        else if (anchor === "end") left -= width;
        var baseline = parseFloat(element.getAttribute("y")) || 0;
        var central = element.getAttribute("dominant-baseline") === "central";
        box = { x: left, y: central ? baseline - size * 0.6 : baseline - size, width: width, height: size * 1.2 };
      } else {
        var value = function (name) {
          return parseFloat(element.getAttribute(name)) || 0;
        };
        box = { x: value("x"), y: value("y"), width: value("width"), height: value("height") };
      }
    }
    var matrix = toSvgSpace(element, svg);
    var corners = [
      mapPoint(matrix, box.x, box.y),
      mapPoint(matrix, box.x + box.width, box.y),
      mapPoint(matrix, box.x, box.y + box.height),
      mapPoint(matrix, box.x + box.width, box.y + box.height)
    ];
    var xs = corners.map(function (p) { return p.x; });
    var ys = corners.map(function (p) { return p.y; });
    var x = Math.min.apply(null, xs);
    var y = Math.min.apply(null, ys);
    return { x: x, y: y, r: Math.max.apply(null, xs), b: Math.max.apply(null, ys) };
  }
  function grow(box, by) {
    return { x: box.x - by, y: box.y - by, r: box.r + by, b: box.b + by };
  }
  function overlaps(a, b) {
    return a.x < b.r && b.x < a.r && a.y < b.b && b.y < a.b;
  }
  function holds(box, p, by) {
    return p.x >= box.x - by && p.x <= box.r + by && p.y >= box.y - by && p.y <= box.b + by;
  }
  // Whether the segment from p to q passes through the inside of a box.
  function crosses(p, q, box) {
    var t0 = 0, t1 = 1, dx = q.x - p.x, dy = q.y - p.y;
    var edges = [[-dx, p.x - box.x], [dx, box.r - p.x], [-dy, p.y - box.y], [dy, box.b - p.y]];
    for (var i = 0; i < 4; i++) {
      var step = edges[i][0], room = edges[i][1];
      if (step === 0) {
        if (room <= 0) return false;
      } else {
        var t = room / step;
        if (step < 0) t0 = Math.max(t0, t);
        else t1 = Math.min(t1, t);
        if (t0 >= t1) return false;
      }
    }
    return t1 - t0 > 1e-6;
  }
  // Whether two segments cross at a point inside both: lines that meet at
  // an end, as at a shared port, do not cross.
  function segmentsCross(p, q, r, t) {
    var side = function (a, b, c) {
      return (b.x - a.x) * (c.y - a.y) - (b.y - a.y) * (c.x - a.x);
    };
    var d1 = side(r, t, p), d2 = side(r, t, q), d3 = side(p, q, r), d4 = side(p, q, t);
    return ((d1 > 0 && d2 < 0) || (d1 < 0 && d2 > 0)) && ((d3 > 0 && d4 < 0) || (d3 < 0 && d4 > 0));
  }
  // The points of a path's outline: lines, and curves in short steps.
  function outline(element) {
    if (element.tagName.toLowerCase() === "line") {
      var at = function (name) { return parseFloat(element.getAttribute(name)) || 0; };
      return [{ x: at("x1"), y: at("y1") }, { x: at("x2"), y: at("y2") }];
    }
    var points = [];
    var x = 0, y = 0, startX = 0, startY = 0;
    (element.getAttribute("d") || "").replace(/([a-zA-Z])([^a-zA-Z]*)/g, function (_, command, args) {
      var n = (args.match(/-?(?:\\d+\\.?\\d*|\\.\\d+)(?:e[-+]?\\d+)?/gi) || []).map(Number);
      var relative = command === command.toLowerCase();
      var kind = command.toUpperCase();
      var size = { M: 2, L: 2, T: 2, H: 1, V: 1, C: 6, S: 4, Q: 4, A: 7, Z: 0 }[kind];
      if (size === undefined) return "";
      if (size === 0) {
        points.push({ x: startX, y: startY });
        x = startX;
        y = startY;
        return "";
      }
      for (var i = 0; i + size <= n.length; i += size) {
        var c = n.slice(i, i + size);
        var ox = relative ? x : 0, oy = relative ? y : 0;
        var nx = x, ny = y;
        if (kind === "H") nx = c[0] + ox;
        else if (kind === "V") ny = c[0] + oy;
        else {
          nx = c[size - 2] + ox;
          ny = c[size - 1] + oy;
        }
        if (kind === "C" || kind === "Q") {
          var c1 = { x: c[0] + ox, y: c[1] + oy };
          var c2 = kind === "C" ? { x: c[2] + ox, y: c[3] + oy } : c1;
          // A quadratic is the cubic whose controls sit two thirds of the
          // way from each end to its one control.
          if (kind === "Q") {
            c2 = { x: nx + (2 / 3) * (c1.x - nx), y: ny + (2 / 3) * (c1.y - ny) };
            c1 = { x: x + (2 / 3) * (c1.x - x), y: y + (2 / 3) * (c1.y - y) };
          }
          for (var s = 1; s < 8; s++) {
            var t = s / 8, u = 1 - t;
            points.push({
              x: u * u * u * x + 3 * u * u * t * c1.x + 3 * u * t * t * c2.x + t * t * t * nx,
              y: u * u * u * y + 3 * u * u * t * c1.y + 3 * u * t * t * c2.y + t * t * t * ny
            });
          }
        }
        if (kind === "M" && i === 0) {
          startX = nx;
          startY = ny;
        }
        points.push({ x: nx, y: ny });
        x = nx;
        y = ny;
        if (kind === "M") kind = "L";
      }
      return "";
    });
    return points;
  }
  function pathData(points) {
    return points
      .map(function (p, i) {
        var x = Math.round(p.x * 10) / 10, y = Math.round(p.y * 10) / 10;
        if (i === 0) return "M" + x + " " + y;
        return points[i - 1].y === p.y ? "H" + x : points[i - 1].x === p.x ? "V" + y : "L" + x + " " + y;
      })
      .join(" ");
  }
  // The center of a box side, and the side's outward direction.
  function sidePort(box, side) {
    var cx = (box.x + box.r) / 2, cy = (box.y + box.b) / 2;
    return [
      { x: box.r, y: cy, nx: 1, ny: 0 },
      { x: box.x, y: cy, nx: -1, ny: 0 },
      { x: cx, y: box.b, nx: 0, ny: 1 },
      { x: cx, y: box.y, nx: 0, ny: -1 }
    ][side];
  }
  // A point on a box's border keeps its place as the port of that side.
  function portAt(box, p) {
    if (!p) return null;
    var near = function (a, b) { return Math.abs(a - b) < 1.5; };
    var inX = p.x >= box.x - 1.5 && p.x <= box.r + 1.5, inY = p.y >= box.y - 1.5 && p.y <= box.b + 1.5;
    if (near(p.x, box.r) && inY) return { x: box.r, y: p.y, nx: 1, ny: 0 };
    if (near(p.x, box.x) && inY) return { x: box.x, y: p.y, nx: -1, ny: 0 };
    if (near(p.y, box.b) && inX) return { x: p.x, y: box.b, nx: 0, ny: 1 };
    if (near(p.y, box.y) && inX) return { x: p.x, y: box.y, nx: 0, ny: -1 };
    return null;
  }
  // A free port on a box side: its center, or else a step along the side,
  // so two edges never meet the box at one point.
  function freePort(box, side, used) {
    var port = sidePort(box, side);
    var across = port.nx !== 0;
    var low = across ? box.y : box.x, high = across ? box.b : box.r;
    var steps = [0, 16, -16, 32, -32];
    for (var i = 0; i < steps.length; i++) {
      var p = { x: across ? port.x : port.x + steps[i], y: across ? port.y + steps[i] : port.y, nx: port.nx, ny: port.ny };
      var along = across ? p.y : p.x;
      if (along < low + 8 || along > high - 8) continue;
      if (!used.some(function (u) { return Math.hypot(u.x - p.x, u.y - p.y) < 8; })) return p;
    }
    return port;
  }
  // An orthogonal route from box a to box b around the other boxes. Each
  // pair of sides that face the other box is tried; the route with the
  // fewest bends and the fewest runs along earlier edges wins, then the
  // shortest. A point on a box's border keeps its place as that end's port.
  function route(a, b, boxes, taken, used, startHint, endHint) {
    var right = b.x + b.r > a.x + a.r, below = b.y + b.b > a.y + a.b;
    var fromSides = portAt(a, startHint) ? [portAt(a, startHint)] : [freePort(a, right ? 0 : 1, used), freePort(a, below ? 2 : 3, used)];
    var toSides = portAt(b, endHint) ? [portAt(b, endHint)] : [freePort(b, right ? 1 : 0, used), freePort(b, below ? 3 : 2, used)];
    var best = null;
    fromSides.forEach(function (from) {
      toSides.forEach(function (to) {
        var found = routeBetween(from, to, boxes, taken);
        if (!best || found.cost < best.cost) best = found;
      });
    });
    return best.points;
  }
  function routeBetween(from, to, boxes, taken) {
    var start = { x: from.x + from.nx * BOX_MARGIN, y: from.y + from.ny * BOX_MARGIN };
    var end = { x: to.x + to.nx * BOX_MARGIN, y: to.y + to.ny * BOX_MARGIN };
    var blocks = boxes.map(function (box) { return grow(box, BOX_MARGIN); });
    var inside = function (x, y) {
      return blocks.some(function (k) {
        return x > k.x + 0.01 && x < k.r - 0.01 && y > k.y + 0.01 && y < k.b - 0.01;
      });
    };
    var lines = function (values) {
      return values.filter(function (v, i) { return values.indexOf(v) === i; }).sort(function (p, q) { return p - q; });
    };
    var xs = lines([start.x, end.x].concat(blocks.map(function (k) { return k.x; }), blocks.map(function (k) { return k.r; })));
    var ys = lines([start.y, end.y].concat(blocks.map(function (k) { return k.y; }), blocks.map(function (k) { return k.b; })));
    var width = xs.length;
    var key = function (i, j, axis) { return ((j * width + i) << 1) | axis; };
    var startAxis = from.nx ? 0 : 1, endAxis = to.nx ? 0 : 1;
    var si = xs.indexOf(start.x), sj = ys.indexOf(start.y), ei = xs.indexOf(end.x), ej = ys.indexOf(end.y);
    // A binary heap of [cost, state].
    var heap = [];
    var push = function (item) {
      heap.push(item);
      for (var i = heap.length - 1; i > 0; ) {
        var parent = (i - 1) >> 1;
        if (heap[parent][0] <= heap[i][0]) break;
        var swap = heap[parent];
        heap[parent] = heap[i];
        heap[i] = swap;
        i = parent;
      }
    };
    var pop = function () {
      var top = heap[0], last = heap.pop();
      if (heap.length) {
        heap[0] = last;
        for (var i = 0; ; ) {
          var l = 2 * i + 1, r = l + 1, m = i;
          if (l < heap.length && heap[l][0] < heap[m][0]) m = l;
          if (r < heap.length && heap[r][0] < heap[m][0]) m = r;
          if (m === i) break;
          var swap = heap[m];
          heap[m] = heap[i];
          heap[i] = swap;
          i = m;
        }
      }
      return top;
    };
    var cost = {}, previous = {};
    var first = key(si, sj, startAxis);
    cost[first] = 0;
    push([0, first]);
    // A bend costs more than any detour, so the fewest bends win.
    var BEND = 1000;
    var found = null;
    while (heap.length) {
      var current = pop();
      var state = current[1];
      if (current[0] > cost[state]) continue;
      var axis = state & 1, cell = state >> 1, ci = cell % width, cj = (cell - ci) / width;
      if (ci === ei && cj === ej) {
        found = state;
        break;
      }
      [[1, 0, 0], [-1, 0, 0], [0, 1, 1], [0, -1, 1]].forEach(function (move) {
        var ni = ci + move[0], nj = cj + move[1];
        if (ni < 0 || nj < 0 || ni >= width || nj >= ys.length) return;
        var mx = (xs[ci] + xs[ni]) / 2, my = (ys[cj] + ys[nj]) / 2;
        if (inside(xs[ni], ys[nj]) || inside(mx, my)) return;
        var next = key(ni, nj, move[2]);
        var x1 = Math.min(xs[ci], xs[ni]), x2 = Math.max(xs[ci], xs[ni]);
        var y1 = Math.min(ys[cj], ys[nj]), y2 = Math.max(ys[cj], ys[nj]);
        // Running along an earlier edge reads as one line: avoid it more
        // than a bend.
        var shared = taken.some(function (segment) {
          var p = segment[0], q = segment[1];
          return move[2] === 0
            ? p.y === q.y && p.y === y1 && Math.min(p.x, q.x) < x2 && Math.max(p.x, q.x) > x1
            : p.x === q.x && p.x === x1 && Math.min(p.y, q.y) < y2 && Math.max(p.y, q.y) > y1;
        });
        // Crossing an edge costs more than any bend.
        var crossing = taken.some(function (segment) {
          return segmentsCross({ x: xs[ci], y: ys[cj] }, { x: xs[ni], y: ys[nj] }, segment[0], segment[1]);
        });
        var total =
          current[0] +
          (x2 - x1) +
          (y2 - y1) +
          (crossing ? 100000 : 0) +
          (shared ? 1500 : 0) +
          (move[2] !== axis ? BEND : 0) +
          (ni === ei && nj === ej && move[2] !== endAxis ? BEND : 0);
        if (cost[next] === undefined || total < cost[next]) {
          cost[next] = total;
          previous[next] = state;
          push([total, next]);
        }
      });
    }
    var middle = [];
    if (found !== null) {
      for (var s = found; s !== undefined; s = previous[s]) {
        var c = s >> 1, i = c % width;
        middle.unshift({ x: xs[i], y: ys[(c - i) / width] });
      }
    } else if (startAxis === 0) {
      var mx = (start.x + end.x) / 2;
      middle = [start, { x: mx, y: start.y }, { x: mx, y: end.y }, end];
    } else {
      var my = (start.y + end.y) / 2;
      middle = [start, { x: start.x, y: my }, { x: end.x, y: my }, end];
    }
    var points = [{ x: from.x, y: from.y }].concat(middle, [{ x: to.x, y: to.y }]);
    // Straight runs keep only their ends.
    return {
      cost: found !== null ? cost[found] : Infinity,
      points: points.filter(function (p, i) {
        var before = points[i - 1], after = points[i + 1];
        if (before && before.x === p.x && before.y === p.y) return false;
        return !(before && after && ((before.x === p.x && p.x === after.x) || (before.y === p.y && p.y === after.y)));
      })
    };
  }
  // Whether the last layout was of the final code, for a layout again.
  var layoutFinal = false;
  function layoutDiagrams(final) {
    layoutFinal = final;
    document.body.querySelectorAll("svg").forEach(function (svg) {
      if (!svg.querySelector(".node, .edge, [marker-end], path, line")) return;
      var viewBox = (svg.getAttribute("viewBox") || "").split(/[\\s,]+/).map(Number);
      var view = viewBox.length === 4 && viewBox[2] > 0 ? { x: viewBox[0], y: viewBox[1], r: viewBox[0] + viewBox[2], b: viewBox[1] + viewBox[3] } : null;
      var inDefs = function (element) { return !!element.closest("defs, marker, symbol, clipPath, mask, pattern"); };
      // A legend that the last layout moved up starts from its own place.
      svg.querySelectorAll("[data-onyx-transform]").forEach(function (group) {
        var transform = group.getAttribute("data-onyx-transform");
        if (transform) group.setAttribute("transform", transform);
        else group.removeAttribute("transform");
        group.removeAttribute("data-onyx-transform");
      });
      var backdrops = [];
      var boxes = [];
      // Legend items: a key and its text, which edges route around.
      var legends = [];
      var nodes = {};
      var shapes = [];
      svg.querySelectorAll("rect").forEach(function (rect) {
        if (inDefs(rect)) return;
        var box = boxOf(rect, svg);
        var width = box.r - box.x, height = box.b - box.y;
        if (rect.classList.contains("swatch") || (width <= 16 && height <= 16)) {
          Array.prototype.forEach.call(rect.parentNode.querySelectorAll(":scope > text"), function (text) {
            var label = boxOf(text, svg);
            box = { x: Math.min(box.x, label.x), y: Math.min(box.y, label.y), r: Math.max(box.r, label.r), b: Math.max(box.b, label.b) };
          });
          legends.push(grow(box, 2));
          return;
        }
        shapes.push({ rect: rect, box: box, width: width, height: height });
      });
      var within = function (inner, outer) {
        return inner !== outer && inner.x >= outer.x - 1 && inner.r <= outer.r + 1 && inner.y >= outer.y - 1 && inner.b <= outer.b + 1;
      };
      // A rect around other boxes, such as a panel or a group's frame, is a
      // surface: edges cross it and labels sit on it. A node's own rect is a
      // box.
      // A rect across the whole view frames it, and follows the fitted view.
      var frames = [];
      var surfaces = shapes.filter(function (shape) {
        if (shape.rect.closest(".node")) return false;
        if (view && shape.width >= 0.9 * (view.r - view.x) && shape.height >= 0.9 * (view.b - view.y)) {
          frames.push(shape.rect);
          return true;
        }
        return shapes.some(function (other) {
          return other.width > 16 && other.height > 16 && within(other.box, shape.box) && !within(shape.box, other.box);
        });
      });
      shapes.forEach(function (shape) {
        if (surfaces.indexOf(shape) >= 0) return;
        boxes.push(shape.box);
        var node = shape.rect.closest(".node");
        if (node && node.id && shape.rect.parentNode === node) nodes[node.id] = shape.box;
      });
      // A surface around every box is the drawing's backdrop: it gives the
      // halo its colour.
      surfaces.forEach(function (shape) {
        if (boxes.every(function (box) { return within(box, shape.box); })) backdrops.push(shape.rect);
      });
      var markerOf = function (element, name) {
        var owner = element.closest("[" + name + "]");
        var value = owner ? owner.getAttribute(name) : "";
        if (!value && window.getComputedStyle) value = getComputedStyle(element)[name === "marker-end" ? "markerEnd" : "markerStart"] || "";
        return value && value !== "none";
      };
      var edges = [];
      var taken = [];
      // Edges that stay as drawn come first, so every route knows them;
      // then the routes, the widest span first, which has the fewest ways
      // around.
      var routes = [];
      var distance = function (box, p) {
        return Math.hypot(Math.max(box.x - p.x, 0, p.x - box.r), Math.max(box.y - p.y, 0, p.y - box.b));
      };
      var nearest = function (p) {
        return boxes.reduce(function (best, box) {
          return !best || distance(box, p) < distance(best, p) ? box : best;
        }, null);
      };
      // A straight line that ran through a box drew as a route last time.
      svg.querySelectorAll("[data-onyx-route]").forEach(function (route) {
        route.remove();
      });
      svg.querySelectorAll("line[data-onyx-routed]").forEach(function (line) {
        line.removeAttribute("data-onyx-routed");
        line.removeAttribute("display");
      });
      svg.querySelectorAll("path, line").forEach(function (element) {
        if (inDefs(element) || element.closest(".node")) return;
        var named = element.hasAttribute("data-from") || element.hasAttribute("data-to");
        if (
          !named &&
          !element.classList.contains("edge") &&
          !element.classList.contains("arr") &&
          !markerOf(element, "marker-end")
        )
          return;
        var edge = { element: element, label: element.getAttribute("data-label") };
        if (named) {
          var a = nodes[element.getAttribute("data-from")], b = nodes[element.getAttribute("data-to")];
          // While the model writes, an edge waits for both of its boxes.
          if (!a || !b) return;
          if (a === b) {
            // A link from a box back to itself loops out of its right side.
            var cy = (a.y + a.b) / 2, rise = (a.b - a.y) / 4, out = a.r + 24;
            edge.points = [{ x: a.r, y: cy - rise }, { x: out, y: cy - rise }, { x: out, y: cy + rise }, { x: a.r, y: cy + rise }];
            element.setAttribute("d", pathData(edge.points.map(function (p) { return toElementSpace(element, svg, p); })));
            for (var m = 1; m < edge.points.length; m++) taken.push([edge.points[m - 1], edge.points[m]]);
          } else {
            routes.push({ edge: edge, from: a, to: b });
          }
        } else {
          var drawn = toSvgSpace(element, svg);
          var points = outline(element).map(function (p) { return mapPoint(drawn, p.x, p.y); });
          if (points.length < 2) return;
          var first = points[0], last = points[points.length - 1];
          var through = false;
          for (var i = 1; i < points.length && !through; i++) {
            for (var k = 0; k < boxes.length && !through; k++) {
              var box = boxes[k];
              if (holds(box, first, 2) || holds(box, last, 2)) continue;
              through = crosses(points[i - 1], points[i], box);
            }
          }
          var from = through ? nearest(first) : null;
          var to = from ? nearest(last) : null;
          if (from && to && from !== to) {
            routes.push({ edge: edge, from: from, to: to, first: first, last: last });
          } else {
            edge.points = points;
            for (var n = 1; n < points.length; n++) taken.push([points[n - 1], points[n]]);
          }
        }
        edges.push(edge);
      });
      var span = function (item) {
        return Math.hypot(item.from.x + item.from.r - item.to.x - item.to.r, item.from.y + item.from.b - item.to.y - item.to.b);
      };
      // Boxes side by side or one above the other can meet in a straight
      // line, which takes their facing ports first.
      var aligned = function (item) {
        var a = item.from, b = item.to;
        return (a.y < b.b && b.y < a.b) || (a.x < b.r && b.x < a.r) ? 0 : 1;
      };
      // The ends of the edges that stay as drawn and of each route so far.
      var used = [];
      edges.forEach(function (edge) {
        if (edge.points) used.push(edge.points[0], edge.points[edge.points.length - 1]);
      });
      routes
        .map(function (item, index) { return { item: item, index: index }; })
        .sort(function (p, q) { return aligned(p.item) - aligned(q.item) || span(q.item) - span(p.item) || p.index - q.index; })
        .forEach(function (entry) {
          var item = entry.item;
          var points = route(item.from, item.to, boxes.concat(legends), taken, used, item.first, item.last);
          used.push(points[0], points[points.length - 1]);
          var element = item.edge.element;
          // A line has no path data: a path in its place draws the route.
          if (element.tagName.toLowerCase() === "line") {
            var path = document.createElementNS(SVG_NS, "path");
            Array.prototype.forEach.call(element.attributes, function (attribute) {
              if (!/^(x1|y1|x2|y2)$/.test(attribute.name)) path.setAttribute(attribute.name, attribute.value);
            });
            path.setAttribute("data-onyx-route", "");
            if (!path.hasAttribute("fill")) path.setAttribute("fill", "none");
            element.setAttribute("data-onyx-routed", "");
            element.setAttribute("display", "none");
            element.after(path);
            item.edge.element = path;
            element = path;
          }
          element.setAttribute(
            "d",
            pathData(points.map(function (p) { return toElementSpace(element, svg, p); }))
          );
          item.edge.points = points;
          for (var n = 1; n < points.length; n++) taken.push([points[n - 1], points[n]]);
        });
      // A diagram has edges or nodes; other drawings, such as icons, keep
      // their own layout.
      if (edges.length === 0 && !svg.querySelector(".node")) return;
      // The frame's own labels follow their edge.
      svg.querySelectorAll("text[data-onyx-label]").forEach(function (text) {
        text.remove();
      });
      edges.forEach(function (edge) {
        if (!edge.label) return;
        var text = document.createElementNS(SVG_NS, "text");
        text.setAttribute("class", "edge-label");
        text.setAttribute("data-onyx-label", "");
        text.textContent = edge.label;
        edge.element.after(text);
        edge.text = text;
      });
      var segments = [];
      var keepOut = boxes.slice();
      edges.forEach(function (edge) {
        for (var i = 1; i < edge.points.length; i++) segments.push({ p: edge.points[i - 1], q: edge.points[i], edge: edge });
        // An arrowhead reaches about 5 units from its point.
        var end = edge.points[edge.points.length - 1];
        keepOut.push(grow({ x: end.x, y: end.y, r: end.x, b: end.y }, 5));
        if (markerOf(edge.element, "marker-start")) {
          var start = edge.points[0];
          keepOut.push(grow({ x: start.x, y: start.y, r: start.x, b: start.y }, 5));
        }
      });
      var gapTo = function (edge, center) {
        var best = Infinity;
        for (var i = 1; i < edge.points.length; i++) {
          var p = edge.points[i - 1], q = edge.points[i];
          var dx = q.x - p.x, dy = q.y - p.y, length = dx * dx + dy * dy;
          var t = length ? Math.max(0, Math.min(1, ((center.x - p.x) * dx + (center.y - p.y) * dy) / length)) : 0;
          best = Math.min(best, Math.hypot(p.x + t * dx - center.x, p.y + t * dy - center.y));
        }
        return best;
      };
      // How far a box is from the nearest box.
      var room = function (box) {
        return Math.min.apply(null, boxes.map(function (k) {
          return Math.hypot(Math.max(k.x - box.r, 0, box.x - k.r), Math.max(k.y - box.b, 0, box.y - k.b));
        }).concat([Infinity]));
      };
      // Labels: free-standing texts near an edge, outside boxes and legends.
      var labels = [];
      var fixed = [];
      var legendGroups = [];
      var legendTexts = [];
      svg.querySelectorAll("text").forEach(function (text) {
        if (inDefs(text) || text.closest(".node")) return;
        var box = boxOf(text, svg);
        var center = { x: (box.x + box.r) / 2, y: (box.y + box.b) / 2 };
        var legend = Array.prototype.some.call(text.parentNode.children, function (sibling) {
          return (
            sibling.tagName.toLowerCase() === "rect" &&
            (sibling.classList.contains("swatch") || parseFloat(sibling.getAttribute("width")) <= 16)
          );
        });
        if (legend) {
          legendGroups.push(text.parentNode);
          legendTexts.push(box);
        }
        if (legend || boxes.some(function (b) { return holds(b, center, 0); })) {
          fixed.push(box);
          return;
        }
        var owner = edges.filter(function (edge) { return edge.text === text; })[0];
        if (!owner && edges.length) {
          owner = edges.reduce(function (best, edge) {
            return !best || gapTo(edge, center) < gapTo(best, center) ? edge : best;
          }, null);
          var gap = gapTo(owner, center) - (box.b - box.y) / 2;
          // A text that is nearer a box than any edge, and clear of it, is
          // that box's caption, such as a section name over a column. A
          // text that names itself an edge's label is a label.
          var caption =
            !/edge/i.test(text.getAttribute("class") || "") &&
            !boxes.some(function (b) { return overlaps(grow(box, -2), b); }) &&
            room(box) <= gap;
          if (gap > 40 || caption) owner = null;
        }
        if (owner) labels.push({ text: text, box: box, edge: owner, generated: owner.text === text });
        else fixed.push(box);
      });
      // Where the halo of a label on a line takes its colour: a backdrop
      // that the SVG draws, or the nearest filled box around it.
      var halo = "";
      backdrops.concat([svg.parentNode]).some(function (element) {
        for (var at = element; at && at.nodeType === 1 && !halo; at = at.parentNode) {
          var style = getComputedStyle(at);
          var paint = at === element && backdrops.indexOf(element) >= 0 ? style.fill : style.backgroundColor;
          if (paint && !/^(none|transparent)$|, 0\\)$|\\/ 0\\)$/.test(paint)) halo = paint;
          if (backdrops.indexOf(element) >= 0) break;
        }
        return !!halo;
      });
      if (halo) svg.style.setProperty("--onyx-halo", halo);
      var placed = fixed.slice();
      // "own" is how a candidate may meet its own edge: "beside" it, a little
      // apart, or "on" it, over a halo.
      var free = function (box, edge, own) {
        // On its line, over the halo, a label may touch its own line; it
        // keeps 2 units from boxes, arrowheads and other edges.
        var clear = grow(box, own === "on" ? 2 : LABEL_CLEARANCE);
        var near = grow(box, 2);
        return (
          !keepOut.some(function (k) { return overlaps(clear, k); }) &&
          !placed.some(function (k) { return overlaps(near, k); }) &&
          !segments.some(function (s) {
            if (s.edge !== edge) return crosses(s.p, s.q, clear);
            return own === "beside" && crosses(s.p, s.q, near);
          })
        );
      };
      labels.forEach(function (label) {
        var width = label.box.r - label.box.x, height = label.box.b - label.box.y;
        var center = { x: (label.box.x + label.box.r) / 2, y: (label.box.y + label.box.b) / 2 };
        if (!label.generated) label.text.classList.add("onyx-label");
        // A reader takes a label for the nearest edge's.
        var nearestIsOwn = function (box) {
          var middle = { x: (box.x + box.r) / 2, y: (box.y + box.b) / 2 };
          var mine = gapTo(label.edge, middle);
          return !edges.some(function (other) { return other !== label.edge && gapTo(other, middle) < mine; });
        };
        // A label that the model placed stays where it is when it is clear
        // and reads as its edge's.
        if (
          !label.generated &&
          gapTo(label.edge, center) <= 14 &&
          nearestIsOwn(label.box) &&
          free(label.box, label.edge, "beside")
        ) {
          placed.push(label.box);
          return;
        }
        var points = label.edge.points;
        var anchors = [];
        var longest = 1;
        for (var i = 2; i < points.length; i++) {
          if (Math.hypot(points[i].x - points[i - 1].x, points[i].y - points[i - 1].y) > Math.hypot(points[longest].x - points[longest - 1].x, points[longest].y - points[longest - 1].y)) longest = i;
        }
        var lengths = [0];
        for (var j = 1; j < points.length; j++) lengths.push(lengths[j - 1] + Math.hypot(points[j].x - points[j - 1].x, points[j].y - points[j - 1].y));
        var along = function (share) {
          var goal = lengths[lengths.length - 1] * share;
          for (var k = 1; k < points.length; k++) {
            if (lengths[k] >= goal) {
              var span = lengths[k] - lengths[k - 1] || 1, t = (goal - lengths[k - 1]) / span;
              return { x: points[k - 1].x + t * (points[k].x - points[k - 1].x), y: points[k - 1].y + t * (points[k].y - points[k - 1].y), dx: points[k].x - points[k - 1].x, dy: points[k].y - points[k - 1].y };
            }
          }
          return null;
        };
        var p = points[longest - 1], q = points[longest];
        anchors.push({ x: (p.x + q.x) / 2, y: (p.y + q.y) / 2, dx: q.x - p.x, dy: q.y - p.y });
        [0.5, 0.35, 0.65, 0.2, 0.8].forEach(function (share) {
          var anchor = along(share);
          if (anchor) anchors.push(anchor);
        });
        var at = function (x, y, size) {
          return { x: x - size.width / 2, y: y - size.height / 2, r: x + size.width / 2, b: y + size.height / 2 };
        };
        // Beside the line, on the side away from the boxes; else on the line
        // over a halo.
        var near = function (size) {
          var found = null;
          anchors.some(function (anchor) {
            var length = Math.hypot(anchor.dx, anchor.dy) || 1;
            var normal = { x: -anchor.dy / length, y: anchor.dx / length };
            var offset = (size.width / 2) * Math.abs(normal.x) + (size.height / 2) * Math.abs(normal.y) + 4;
            if (offset > 14) return false;
            found = [-1, 1]
              .map(function (side) {
                return at(anchor.x + normal.x * offset * side, anchor.y + normal.y * offset * side, size);
              })
              .sort(function (m, n) { return room(n) - room(m); })
              .filter(function (box) { return free(box, label.edge, "beside"); })[0] || null;
            return !!found;
          });
          if (found) return found;
          // On the line: along each segment, longest first, from its middle
          // out half a unit at a time. On a curve, the steps nearest the middle of
          // the edge come first.
          var pieces = [];
          for (var n = 1; n < points.length; n++) pieces.push([points[n - 1], points[n], Math.abs(lengths[n - 1] + lengths[n] - lengths[lengths.length - 1])]);
          var straight = pieces.every(function (m) { return m[0].x === m[1].x || m[0].y === m[1].y; });
          pieces.sort(function (m, k) {
            if (!straight) return m[2] - k[2];
            return Math.hypot(k[1].x - k[0].x, k[1].y - k[0].y) - Math.hypot(m[1].x - m[0].x, m[1].y - m[0].y);
          });
          // Centered on the line first; then moved across it, still over
          // it, when something sits close on one side.
          var across = function (piece) {
            var length = Math.hypot(piece[1].x - piece[0].x, piece[1].y - piece[0].y) || 1;
            var normal = { x: -(piece[1].y - piece[0].y) / length, y: (piece[1].x - piece[0].x) / length };
            return { normal: normal, reach: Math.min(size.width, size.height) / 2 - 1 };
          };
          var widest = pieces.reduce(function (most, piece) { return Math.max(most, across(piece).reach); }, 0);
          for (var shift = 0; shift <= widest && !found; shift = shift > 0 ? -shift : 1 - shift) {
            pieces.some(function (piece) {
              var length = Math.hypot(piece[1].x - piece[0].x, piece[1].y - piece[0].y);
              var side = across(piece);
              if (Math.abs(shift) > side.reach) return false;
              for (var step = 0; step <= length / 2 && !found; step += 0.5) {
                [0.5 + step / length, 0.5 - step / length].some(function (t) {
                  var box = at(
                    piece[0].x + t * (piece[1].x - piece[0].x) + side.normal.x * shift,
                    piece[0].y + t * (piece[1].y - piece[0].y) + side.normal.y * shift,
                    size
                  );
                  if (free(box, label.edge, "on") && (!shift || nearestIsOwn(box))) found = box;
                  return !!found;
                });
              }
              return !!found;
            });
          }
          return found;
        };
        var single = { width: width, height: height };
        var choice = near(single);
        // A label of the frame's own that has no room near its edge on one
        // line tries two, split at the space nearest its middle.
        var words = label.generated ? label.text.textContent.split(" ") : [];
        var lines = null;
        if (!choice && words.length > 1) {
          var middle = label.text.textContent.length / 2;
          var split = 1;
          for (var w = 1, count = words[0].length; w < words.length; count += words[w].length + 1, w++) {
            if (Math.abs(count - middle) < Math.abs(words.slice(0, split).join(" ").length - middle)) split = w;
          }
          var wrapped = [words.slice(0, split).join(" "), words.slice(split).join(" ")];
          var longestLine = Math.max(wrapped[0].length, wrapped[1].length);
          choice = near({ width: (width * longestLine) / label.text.textContent.length, height: height * 2 });
          if (choice) lines = wrapped;
        }
        // Farther out: the free spot nearest the edge, beside it or straight
        // above, below or to a side of a point on it. A spot with no other
        // edge between it and its own comes first.
        var nearestGap = Infinity;
        var hidden = false;
        if (!choice) {
          anchors.forEach(function (anchor) {
            var size = Math.hypot(anchor.dx, anchor.dy) || 1;
            [[-anchor.dy / size, anchor.dx / size], [anchor.dy / size, -anchor.dx / size], [0, -1], [0, 1], [1, 0], [-1, 0]].forEach(function (direction) {
              var extent = (width / 2) * Math.abs(direction[0]) + (height / 2) * Math.abs(direction[1]);
              for (var level = 0; level < 10; level++) {
                var offset = extent + LABEL_CLEARANCE + 2 + level * 8;
                var box = at(anchor.x + direction[0] * offset, anchor.y + direction[1] * offset, single);
                if (!free(box, label.edge, "beside")) continue;
                var spot = { x: (box.x + box.r) / 2, y: (box.y + box.b) / 2 };
                var distance = gapTo(label.edge, spot);
                var behind = segments.some(function (s) {
                  return s.edge !== label.edge && segmentsCross(anchor, spot, s.p, s.q);
                });
                if (!choice || (hidden && !behind) || (hidden === behind && distance < nearestGap)) {
                  nearestGap = distance;
                  hidden = behind;
                  choice = box;
                }
                break;
              }
            });
          });
        }
        var box = choice || label.box;
        if (choice || label.generated) {
          var center = toElementSpace(label.text, svg, { x: (box.x + box.r) / 2, y: (box.y + box.b) / 2 });
          var x = String(Math.round(center.x * 10) / 10);
          label.text.setAttribute("x", x);
          label.text.setAttribute("y", String(Math.round(center.y * 10) / 10));
          label.text.setAttribute("text-anchor", "middle");
          label.text.setAttribute("dominant-baseline", "central");
          if (lines) {
            label.text.textContent = "";
            lines.forEach(function (line, index) {
              var span = document.createElementNS(SVG_NS, "tspan");
              span.setAttribute("x", x);
              span.setAttribute("dy", index ? "1.2em" : "-0.6em");
              span.textContent = line;
              label.text.appendChild(span);
            });
          }
          // A font's central baseline is not always the middle of its text,
          // so the label moves by what its drawn box is off from the spot.
          var drawn = boxOf(label.text, svg);
          var off = (box.y + box.b) / 2 - (drawn.y + drawn.b) / 2;
          if (Math.abs(off) >= 0.1) {
            var moved = toElementSpace(label.text, svg, { x: (box.x + box.r) / 2, y: (box.y + box.b) / 2 + off });
            label.text.setAttribute("y", String(Math.round(moved.y * 10) / 10));
          }
        }
        placed.push(box);
      });
      // A legend far below the drawing moves up under it, so the view does
      // not keep the empty band between them.
      var legendBoxes = legendGroups.map(function (group) { return boxOf(group, svg); });
      var bottom = -Infinity;
      boxes.concat(placed).forEach(function (box) {
        if (legendTexts.indexOf(box) < 0) bottom = Math.max(bottom, box.b);
      });
      segments.forEach(function (s) { bottom = Math.max(bottom, s.p.y, s.q.y); });
      var top = Math.min.apply(null, legendBoxes.map(function (box) { return box.y; }).concat([Infinity]));
      if (
        final &&
        top - bottom > 40 &&
        legendGroups.every(function (group) { return group.tagName.toLowerCase() === "g" && group.parentNode === svg; })
      ) {
        legendGroups.forEach(function (group) {
          if (group.hasAttribute("data-onyx-transform")) return;
          var transform = group.getAttribute("transform") || "";
          group.setAttribute("data-onyx-transform", transform);
          group.setAttribute("transform", ("translate(0 " + -(top - bottom - 24) + ") " + transform).trim());
        });
      }
      if (!view) return;
      // The view holds every route and label, and fits content that leaves
      // much of it empty.
      var content = null;
      var add = function (box) {
        content = content ? { x: Math.min(content.x, box.x), y: Math.min(content.y, box.y), r: Math.max(content.r, box.r), b: Math.max(content.b, box.b) } : box;
      };
      boxes.forEach(add);
      // Legend texts count where their groups are now, with the SVG's children.
      placed.forEach(function (box) {
        if (legendTexts.indexOf(box) < 0) add(box);
      });
      segments.forEach(function (s) {
        add({ x: Math.min(s.p.x, s.q.x), y: Math.min(s.p.y, s.q.y), r: Math.max(s.p.x, s.q.x), b: Math.max(s.p.y, s.q.y) });
      });
      Array.prototype.forEach.call(svg.children, function (child) {
        var tag = child.tagName.toLowerCase();
        if (!child.getBBox || /^(defs|title|desc|style|metadata)$/.test(tag) || frames.indexOf(child) >= 0) return;
        add(boxOf(child, svg));
      });
      if (!content) return;
      // The view keeps its width, so the drawing keeps its scale; it only
      // grows to hold content past a side. An empty band at the top goes as
      // soon as content shows, so what has drawn stays in place; one at the
      // bottom goes once the code is complete.
      var height = view.b - view.y, pad = 16;
      var next = {
        x: Math.min(view.x, content.x - pad),
        y: content.y - view.y > 0.15 * height ? content.y - pad : Math.min(view.y, content.y - pad),
        r: Math.max(view.r, content.r + pad),
        b: final && view.b - content.b > 0.15 * height ? content.b + pad : Math.max(view.b, content.b + pad)
      };
      if (next.x === view.x && next.y === view.y && next.r === view.r && next.b === view.b) return;
      var round = function (v) { return Math.round(v * 10) / 10; };
      svg.setAttribute("viewBox", [next.x, next.y, next.r - next.x, next.b - next.y].map(round).join(" "));
      // A backdrop that framed the old view frames the new one.
      frames.forEach(function (rect) {
        var box = boxOf(rect, svg);
        var start = toElementSpace(rect, svg, { x: next.x + (box.x - view.x), y: next.y + (box.y - view.y) });
        var end = toElementSpace(rect, svg, { x: next.r - (view.r - box.r), y: next.b - (view.b - box.b) });
        rect.setAttribute("x", String(round(Math.min(start.x, end.x))));
        rect.setAttribute("y", String(round(Math.min(start.y, end.y))));
        rect.setAttribute("width", String(round(Math.abs(end.x - start.x))));
        rect.setAttribute("height", String(round(Math.abs(end.y - start.y))));
      });
    });
  }
  // A clickable part of a drawing takes the keyboard's focus, and Enter or
  // Space clicks it, as a button does.
  var CLICKABLE = "svg [onclick]";
  function markClickable() {
    document.body.querySelectorAll(CLICKABLE).forEach(function (element) {
      if (!element.hasAttribute("tabindex")) element.setAttribute("tabindex", "0");
      if (!element.hasAttribute("role")) element.setAttribute("role", "button");
    });
  }
  document.addEventListener("keydown", function (event) {
    if (event.key !== "Enter" && event.key !== " ") return;
    var target = event.target;
    if (!target || !target.matches || !target.matches(CLICKABLE)) return;
    event.preventDefault();
    target.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
  });
  // A hosted page's tabs work from their roles alone: a tab shows the panel
  // that its aria-controls names, and the arrow, Home and End keys move
  // between the tabs of a list. A chart that was drawn in a hidden panel
  // takes its size when the panel shows.
  var TAB = '[role="tab"]';
  function tabsOf(tab) {
    var list = tab.closest('[role="tablist"]');
    return list ? Array.prototype.slice.call(list.querySelectorAll(TAB)) : [];
  }
  function selectTab(tab) {
    tabsOf(tab).forEach(function (other) {
      var selected = other === tab;
      other.setAttribute("aria-selected", String(selected));
      other.tabIndex = selected ? 0 : -1;
      var panel = document.getElementById(other.getAttribute("aria-controls") || "");
      if (!panel) return;
      panel.hidden = !selected;
      if (!selected) return;
      chartLibraries.forEach(function (Chart) {
        Object.keys(Chart.instances).forEach(function (id) {
          var chart = Chart.instances[id];
          if (panel.contains(chart.canvas)) chart.resize();
        });
      });
    });
  }
  function layoutTabs() {
    document.body.querySelectorAll('[role="tablist"]').forEach(function (list) {
      var tab = list.querySelector(TAB + '[aria-selected="true"]') || list.querySelector(TAB);
      if (tab) selectTab(tab);
    });
  }
  if (init.page) {
    document.addEventListener("click", function (event) {
      var tab = event.target && event.target.closest && event.target.closest(TAB);
      if (tab) selectTab(tab);
    });
    document.addEventListener("keydown", function (event) {
      var tab = event.target && event.target.closest && event.target.closest(TAB);
      var tabs = tab ? tabsOf(tab) : [];
      var at = tabs.indexOf(tab);
      var moves = { ArrowRight: at + 1, ArrowLeft: at - 1, Home: 0, End: tabs.length - 1 };
      if (at < 0 || !Object.prototype.hasOwnProperty.call(moves, event.key)) return;
      event.preventDefault();
      var next = tabs[(moves[event.key] + tabs.length) % tabs.length];
      selectTab(next);
      next.focus();
    });
  }
  // The outline icon font loads when the visual first uses its classes.
  var iconsLoaded = false;
  function loadIcons() {
    if (iconsLoaded || !document.querySelector('[class~="ti"]')) return;
    iconsLoaded = true;
    var link = document.createElement("link");
    link.rel = "stylesheet";
    link.href = (init.libraryBase || "/widget-libs/") + "tabler-icons.css";
    document.head.appendChild(link);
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
      layoutDiagrams(true);
      loadIcons();
      markClickable();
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
    if (!theme.reducedMotion)
      added.forEach(function (node) {
        if (node.animate && node.tagName !== "SCRIPT" && node.tagName !== "STYLE")
          node.animate([{ opacity: 0 }, { opacity: 1 }], {
            duration: 240,
            easing: "ease-out"
          });
      });
    layoutNodes();
    layoutDiagrams(final);
    loadIcons();
    markClickable();
    size();
    if (final) {
      rendered = true;
      runScripts();
    }
  }
  var chartLibraries = [];
  // The colours that the bridge gave each dataset, until the visual sets its own.
  var seriesColors = new WeakMap();
  // The dot colour that the bridge gave each line, until the page sets its own.
  var pointColors = new WeakMap();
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
    // New values keep the reader's place in a long table.
    var top = view.table.scrollTop;
    view.table.replaceChildren(table);
    view.table.scrollTop = top;
  }
  function removeTableView(chart) {
    var view = tables.get(chart);
    if (!view) return;
    view.box.classList.remove("onyx-table-view");
    view.toggle.remove();
    view.table.remove();
    tables.delete(chart);
  }
  // A chart in a card gets a chart and table switch at the card's top right.
  // The switch belongs to the card's live chart: a chart that the visual
  // destroys, or whose canvas it replaced, gives it up to the next. The
  // table lies over the chart's box and scrolls in it, so the switch moves
  // nothing: the keyboard reaches the scroll area.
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
    table.tabIndex = 0;
    table.setAttribute("role", "region");
    table.setAttribute("aria-label", "Table");
    var show = function (showTable) {
      toggle.firstChild.setAttribute("aria-pressed", String(!showTable));
      toggle.lastChild.setAttribute("aria-pressed", String(showTable));
      table.hidden = !showTable;
      box.classList.toggle("onyx-table-view", showTable);
      cardViews.set(card, showTable ? "table" : "chart");
    };
    show(showsTable);
    tables.set(chart, { table: table, toggle: toggle, box: box });
    toggleOwners.set(toggle, chart);
    toggle.addEventListener("click", function (event) {
      var button = event.target.closest("button");
      if (!button) return;
      show(button === toggle.lastChild);
      if (!table.hidden) fillTable(chart);
    });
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
    // A hosted page's charts: the legend above the chart, bars as wide as
    // their slots allow, no axis line, and thin lines with a dot per point.
    if (init.page) {
      d.plugins.legend.position = "top";
      d.plugins.legend.labels.font = { size: 12 };
      d.elements.bar.borderRadius = 2;
      d.datasets.bar.maxBarThickness = 40;
      d.scales.category.border = { display: false };
      d.elements.line.borderWidth = 1.5;
      d.elements.point.radius = 3;
    }
    // A chart fills its container, which then needs a height of its own. In
    // a container whose height follows its content, such as a card, the
    // chart keeps its canvas's own height, or 260px, instead of growing.
    Chart.register({
      id: "onyxHeight",
      beforeInit: function (chart) {
        var canvas = chart.canvas, parent = canvas && canvas.parentNode;
        if (!parent || !parent.getBoundingClientRect) return;
        var display = canvas.style.display;
        var withCanvas = parent.getBoundingClientRect().height;
        canvas.style.display = "none";
        var without = parent.getBoundingClientRect().height;
        canvas.style.display = display;
        if (Math.abs(withCanvas - without) < 1) return;
        var style = getComputedStyle(parent);
        var width = parent.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
        var ratio = Math.max(1, width / (parseFloat(canvas.style.height) || 260));
        // The chart's own options, which each update resolves again.
        [chart.config.options, chart.options].forEach(function (options) {
          options.maintainAspectRatio = true;
          options.aspectRatio = ratio;
        });
      }
    });
    Chart.register({
      id: "onyxTable",
      afterInit: addTableView,
      afterUpdate: function (chart) {
        var view = tables.get(chart);
        if (view && !view.table.hidden) fillTable(chart);
      },
      afterDestroy: removeTableView
    });
    // A dataset's endLabel is a text at its last point: the value of a
    // target line, or the name of a goal. It sits after the point where the
    // chart has room, else above the line and ending at the point.
    Chart.register({
      id: "onyxEndLabel",
      afterDatasetsDraw: function (chart) {
        chart.data.datasets.forEach(function (dataset, index) {
          if (typeof dataset.endLabel !== "string" || !chart.isDatasetVisible(index)) return;
          var points = chart.getDatasetMeta(index).data;
          var last = null;
          for (var i = points.length - 1; i >= 0 && !last; i--)
            if (!points[i].skip && isFinite(points[i].x) && isFinite(points[i].y)) last = points[i];
          if (!last) return;
          var ctx = chart.ctx;
          ctx.save();
          ctx.font = "11px " + d.font.family;
          ctx.fillStyle = "var(--color-text-muted)";
          var after = last.x + 8 + ctx.measureText(dataset.endLabel).width <= chart.chartArea.right;
          ctx.textAlign = after ? "left" : "right";
          ctx.textBaseline = after ? "middle" : "bottom";
          ctx.fillText(dataset.endLabel, after ? last.x + 8 : last.x - 8, after ? last.y : last.y - 5);
          ctx.restore();
        });
      }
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
    // A hosted page's dot takes its line's colour, not the translucent fill.
    // A function in the defaults makes Chart.js resolve options for each point,
    // so the colour goes on the dataset, after the series colours are set.
    if (init.page) {
      Chart.register({
        id: "onyxPointColor",
        beforeUpdate: function (chart) {
          var lines = chart.config.options.datasets;
          lines = lines && lines.line;
          var chartSetsDots = lines && lines.pointBackgroundColor !== undefined;
          chart.data.datasets.forEach(function (dataset) {
            if ((dataset.type || chart.config.type) !== "line") return;
            if (dataset.pointBackgroundColor !== pointColors.get(dataset)) {
              pointColors.delete(dataset);
              return;
            }
            var color = chartSetsDots ? undefined : dataset.borderColor;
            dataset.pointBackgroundColor = color;
            pointColors.set(dataset, color);
          });
        }
      });
    }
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
  // Each user action in the frame allows one prompt. Events that a script
  // dispatches are not trusted, so the visual's code cannot make one.
  var action;
  var now = Date.now;
  var actedAt;
  var ACTION_MS = 1000;
  // A write of saved data can follow a read on the same press, so it gets
  // the time that a browser keeps a user activation, which the Onyx page checks.
  var DATA_ACTION_MS = 5000;
  ["pointerdown", "keydown"].forEach(function (type) {
    window.addEventListener(
      type,
      function (event) {
        if (!event.isTrusted || event.repeat) return;
        action = type;
        actedAt = now();
      },
      true
    );
  });
  function receive(event) {
    // The page's code shares this window. It can dispatch an event with any
    // source and replace an event's getters, but the browser trusts only its
    // own events, and these getters are from before that code ran.
    if (hostWindow && event.isTrusted && messageSource(event) === hostWindow) {
      var answer = messageData(event);
      if (answer && answer.type === "data") settleData(answer);
      return;
    }
    var data = event.data;
    if (init.native) {
      if (typeof data !== "string") return;
      try { data = JSON.parse(data); } catch { return; }
    } else if (event.source !== parentWindow) return;
    if (!data) return;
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
    root.setAttribute("data-mode", data.mode);
    var reducedMotion = data.reducedMotion === true;
    if (reducedMotion) root.setAttribute("data-motion", "reduced");
    else root.removeAttribute("data-motion");
    theme = { mode: data.mode, variables: variables, reducedMotion: reducedMotion };
    colorCache = new WeakMap();
    chartLibraries.forEach(function (Chart) {
      Object.keys(Chart.instances).forEach(function (id) {
        Chart.instances[id].update();
      });
    });
    callbacks.slice().forEach(function (callback) {
      try {
        callback({ mode: theme.mode, variables: Object.assign({}, variables), reducedMotion: reducedMotion });
      } catch (error) {
        post({ secret: secret, type: "error" });
      }
    });
  }
  window.addEventListener("message", receive);
  if (init.native) document.addEventListener("message", receive);
  // Forms built from the elicit classes, for compatibility with Claude
  // models, work without their own script: options toggle, an "other"
  // option reveals its field, and the footer's buttons send the answers or
  // the skip as the user's message.
  function elicitAnswers(form) {
    // The values of each name, in the order that the names first appear:
    // radios and checkboxes of one name are one answer.
    var names = [];
    var values = Object.create(null);
    form.querySelectorAll("[data-name]").forEach(function (field) {
      var name = field.getAttribute("data-name");
      var value = "";
      if (field.classList.contains("elicit-pills")) {
        value = Array.prototype.filter
          .call(field.querySelectorAll(".elicit-pill"), function (pill) {
            return pill.getAttribute("aria-pressed") === "true";
          })
          .map(function (pill) {
            var other = pill.hasAttribute("data-other") && elicitOther(form, name);
            return other && other.value.trim()
              ? other.value.trim()
              : pill.getAttribute("data-value") || pill.textContent.trim();
          })
          .join(", ");
      } else if (field.type === "radio" || field.type === "checkbox") {
        value = field.checked ? (field.value === "on" ? "yes" : field.value) : "";
      } else if (field.tagName.toLowerCase() === "select" && field.multiple) {
        value = Array.prototype.map
          .call(field.selectedOptions, function (option) {
            return option.value;
          })
          .join(", ");
      } else if (/^(input|select|textarea)$/i.test(field.tagName) && field.type !== "file") {
        value = String(field.value).replace(/\\s*\\n\\s*/g, " / ").trim();
      }
      if (!(name in values)) {
        names.push(name);
        values[name] = [];
      }
      if (value) values[name].push(value);
    });
    return names
      .filter(function (name) {
        return values[name].length > 0;
      })
      .map(function (name) {
        var words = name.replace(/_text$/, "").replace(/_/g, " ").trim();
        return words.charAt(0).toUpperCase() + words.slice(1) + ": " + values[name].join(", ");
      })
      .join(" · ");
  }
  function elicitOther(form, name) {
    return Array.prototype.filter.call(form.querySelectorAll(".elicit-other"), function (field) {
      return field.getAttribute("data-for") === name;
    })[0];
  }
  document.addEventListener("click", function (event) {
    var target = event.target && event.target.closest && event.target.closest(".elicit-pill, .elicit-submit, .elicit-skip");
    var form = target && target.closest(".elicit");
    if (!form) return;
    if (target.classList.contains("elicit-pill")) {
      var group = target.closest(".elicit-pills");
      if (!group) return;
      var multi = group.getAttribute("data-multi") === "true";
      var pressed = target.getAttribute("aria-pressed") === "true";
      if (!multi)
        group.querySelectorAll(".elicit-pill").forEach(function (pill) {
          pill.setAttribute("aria-pressed", "false");
        });
      target.setAttribute("aria-pressed", String(multi ? !pressed : true));
      var other = elicitOther(form, group.getAttribute("data-name"));
      if (other) other.hidden = !group.querySelector('.elicit-pill[data-other][aria-pressed="true"]');
      return;
    }
    event.preventDefault();
    var header = form.querySelector(".elicit-header");
    var title = header ? header.textContent.trim() : "";
    var body = target.classList.contains("elicit-skip")
      ? "Skipped the form; go ahead with the defaults."
      : elicitAnswers(form);
    sendPrompt((title ? title + "\\n" : "") + body);
  });
  document.addEventListener("submit", function (event) {
    if (event.target.closest && event.target.closest(".elicit")) event.preventDefault();
  }, true);
  // A link opens only after the user confirms it in the chat. A click on a
  // web link asks for that; any other link stays in the frame.
  function requestAction(message) {
    if (init.native) {
      if (!action || now() - actedAt > ACTION_MS) return;
      if (action === "keydown") message = { ...message, keyboard: true };
    }
    if (init.native || message.type === "prompt") action = undefined;
    post(message);
  }
  function openLink(url) {
    requestAction({ secret: secret, type: "link", url: String(url) });
  }
  document.addEventListener("click", function (event) {
    // An SVG link may name its target in xlink:href.
    var anchor = event.target && event.target.closest && event.target.closest("a");
    if (!anchor || event.defaultPrevented) return;
    var href =
      anchor.getAttribute("href") ||
      anchor.getAttributeNS("http://www.w3.org/1999/xlink", "href") ||
      "";
    if (!href || href.charAt(0) === "#") return;
    event.preventDefault();
    var url;
    try {
      url = new URL(href, document.baseURI);
    } catch (error) {
      return;
    }
    if (/^https?:$/.test(url.protocol)) openLink(url.href);
  });
  function sendPrompt(text) {
    if (!action) return;
    requestAction({ secret: secret, type: "prompt", text: String(text) });
  }
  // A hosted page's saved data. The Onyx page answers each request by its
  // id, straight to this frame: the page's wrapper passes nothing down.
  var hostWindow = init.page ? parentWindow.parent : null;
  var callGetter = Function.prototype.call;
  function messageGetter(name) {
    return callGetter.bind(Object.getOwnPropertyDescriptor(MessageEvent.prototype, name).get);
  }
  var messageSource = hostWindow && messageGetter("source");
  var messageData = hostWindow && messageGetter("data");
  var NativePromise = Promise;
  var isCount = function (value) {
    return Number.isSafeInteger(value) && value >= 0;
  };
  var dataRequests = Object.create(null);
  var lastDataRequest = 0;
  function dataError(code, message, current) {
    var error = new Error(message);
    error.code = code;
    if (current !== undefined) error.current = current;
    return error;
  }
  function refuseData(code, message) {
    return NativePromise.reject(dataError(code, message));
  }
  // \`build\` gives the message as a literal, as every message is.
  function requestData(write, build) {
    return new NativePromise(function (resolve, reject) {
      if (write && (!action || now() - actedAt > DATA_ACTION_MS)) {
        reject(dataError("no_user_action", "An artifact can change its saved data only within five seconds after a click or a key press, one change for each."));
        return;
      }
      var id = ++lastDataRequest;
      dataRequests[id] = { resolve: resolve, reject: reject, action: write ? action : undefined };
      if (write) action = undefined;
      post(build(id));
    });
  }
  function settleData(answer) {
    var request = dataRequests[answer.id];
    if (!request) return;
    delete dataRequests[answer.id];
    if (answer.ok === true) {
      request.resolve(answer.result);
      return;
    }
    var error = answer.error || {};
    // A stale write did not land. Its user action counts again from now, so
    // the page can write from the current value.
    if (request.action && !action && error.code === "conflict") {
      action = request.action;
      actedAt = now();
    }
    var failure = dataError(String(error.code || "unavailable"), String(error.message || "The data is not available now."), error.current);
    if (typeof error.cause === "string") failure.cause = error.cause;
    request.reject(failure);
  }
  var DATA_NAME = ${PAGE_DATA_NAME};
  var DATA_NAME_RULE = "A name has 1 to 128 characters: letters, digits and . _ : - after a first letter or digit.";
  var DATA_REVISION_RULE = "A revision is the number that a read or a write of the value gave.";
  function isDataName(name) {
    return typeof name === "string" && DATA_NAME.test(name);
  }
  var pageData = Object.freeze({
    list: function () {
      return requestData(false, function (id) {
        return { secret: secret, type: "listData", id: id };
      });
    },
    get: function (name) {
      if (!isDataName(name)) return refuseData("invalid", DATA_NAME_RULE);
      return requestData(false, function (id) {
        return { secret: secret, type: "getData", id: id, name: name };
      });
    },
    set: function (name, value, revision) {
      if (!isDataName(name)) return refuseData("invalid", DATA_NAME_RULE);
      if (revision === undefined) revision = null;
      if (revision !== null && !isCount(revision)) return refuseData("invalid", DATA_REVISION_RULE);
      var json;
      try {
        json = stringify(value);
      } catch (error) {}
      if (typeof json !== "string") return refuseData("invalid", "A saved value must be JSON.");
      if (json.length > ${PAGE_DATA_VALUE_MAX_CHARACTERS})
        return refuseData("too_large", "A saved value can have at most ${PAGE_DATA_VALUE_MAX_CHARACTERS >> 20} MiB.");
      return requestData(true, function (id) {
        return { secret: secret, type: "setData", id: id, name: name, json: json, revision: revision };
      });
    },
    delete: function (name, revision) {
      if (!isDataName(name)) return refuseData("invalid", DATA_NAME_RULE);
      if (!isCount(revision)) return refuseData("invalid", DATA_REVISION_RULE);
      return requestData(true, function (id) {
        return { secret: secret, type: "deleteData", id: id, name: name, revision: revision };
      });
    }
  });
  var REQUEST_NAME = ${PAGE_REQUEST_NAME};
  // A page names one of its data requests. It sends nothing else, so the
  // request does what its publish fixed.
  function runRequest(name) {
    if (typeof name !== "string" || !REQUEST_NAME.test(name))
      return refuseData("invalid", String(init.invalidRequest || "This artifact asked for a data request with a name that is not valid."));
    return requestData(false, function (id) {
      return { secret: secret, type: "runRequest", id: id, name: name };
    });
  }
  Object.defineProperty(window, "onyx", {
    value: Object.freeze({
      get theme() {
        return {
          mode: theme.mode,
          variables: Object.assign({}, theme.variables),
          reducedMotion: theme.reducedMotion === true
        };
      },
      onThemeChange: function (callback) {
        if (typeof callback === "function") callbacks.push(callback);
      },
      applyChartTheme: applyChartTheme,
      sendPrompt: sendPrompt,
      openLink: openLink,
      // Only a hosted page has saved data and data requests.
      data: init.page ? pageData : undefined,
      request: init.page ? runRequest : undefined
    })
  });
  // The plain globals, for compatibility with Claude models.
  Object.defineProperty(window, "sendPrompt", { value: sendPrompt });
  Object.defineProperty(window, "openLink", { value: openLink });
  setInterval(function () {
    post({ secret: secret, type: "alive" });
  }, 1000);
  document.addEventListener("DOMContentLoaded", function () {
    if (loaded) return;
    loaded = true;
    post({ secret: secret, type: "ready" });
    if (init.diagram !== undefined) {
      window.drawDiagram(init.diagram, function () {
        post({ secret: secret, type: "error" });
      });
      new ResizeObserver(size).observe(document.body);
      return;
    }
    layoutNodes();
    layoutDiagrams(true);
    loadIcons();
    markClickable();
    if (init.page) layoutTabs();
    size();
    new ResizeObserver(size).observe(document.body);
  });
  // A font that arrives after a layout changes the size of its text, so
  // the drawings lay out again.
  if (document.fonts)
    document.fonts.addEventListener("loadingdone", function () {
      if (!loaded || init.diagram !== undefined) return;
      layoutNodes();
      layoutDiagrams(layoutFinal);
      size();
    });
}`;
