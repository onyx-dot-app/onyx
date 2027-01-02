## Module: art

Art covers illustrations, icons, patterns, generative pieces and decorative scenes. Here the aim is a rich, finished picture, and the rules on restraint relax: art fills its area, uses more colors and layers shapes for depth.

### SVG or canvas

- **SVG** for illustrations, scenes, icons and patterns of up to a few thousand shapes. It stays crisp at any width, and CSS variables color it directly, so it follows light and dark mode with no script. A drawing whose code is one `<svg>` root fills the column width.
- **Canvas** for many thousands of particles, pixel effects, noise fields and animation that redraws every frame. It needs a script that sizes it and redraws it on theme changes.
- **Generated SVG** for patterns from rules: an HTML visual with an `svg` that holds its `<title>` and `<desc>`, and a script that adds the shapes in a loop. A script draws geometry without text of its own; any caption or label is markup.

### The SVG

- `viewBox="0 0 680 H"` with `role="img"`, a `<title>` and a `<desc>` that says what the picture shows. An art SVG keeps its own `viewBox`: set `H` to the height of the piece, with the drawing filling the view.
- A wide format fits the chat column best: about 2:1 (680 × 340). A square piece is good at 680 × 680 only when the subject needs it; 480 high is a good limit.
- Build with `path`, `circle`, `ellipse`, `polygon` and `rect`. Repeat shapes with `<g transform="rotate(…)">` or `translate(…)` for radial and grid patterns, and with `<use href="#id">` for copies of one shape.
- Texture comes from repetition: parallel lines, dots and hatching, at low opacity.
- Use one `<linearGradient>` or `<radialGradient>` where light falls on a form or the sky changes color. Flat layers of the same hue at different opacities give most of the depth.

### Palette

Build the palette from the theme, so the piece fits Onyx in both modes:

- The series colors `--color-series-1` … `--color-series-8`, `--color-accent` for the focal point, and `--color-text` for line work.
- Vary opacity (`fill-opacity`, `globalAlpha`) for depth, with three to five hues.
- Tones give soft fills with matching lines and text: `class="tone-6"` on a group, then `var(--tone-fill)`, `var(--tone-line)` and `var(--tone-text)`.
- Mix colors toward the background for haze and distance: `color-mix(in srgb, var(--color-series-1) 35%, var(--color-background))`.
- A scene with real-world colors (sky, sea, grass, skin) writes them with `light-dark(<light>, <dark>)`, so each mode gets a fitting version. The frame sets `color-scheme`, so `light-dark()` follows the user's mode.
- The piece can have its own background: a `rect` that covers the view, with a theme color or a scene color. Clip the whole piece to a rect with `rx="12"` in a `clipPath`, so its corners match the radius of cards.

### Kinds of pieces

- **Scenes** (a landscape, a city at night, a room): three depth layers (far, middle, near), each a few large shapes. Far layers are paler and closer to the background color; near layers are stronger.
- **Spot illustrations and icons** (an object, a concept): one subject in the middle of a square or 2:1 area, drawn with a consistent line, such as 2px strokes with round caps and joins in `--color-text`, and one or two tone fills. Simplify the subject to its silhouette and two or three inner details.
- **Patterns** (a background, a tile, a textile): one cell repeated on a grid, with a rule that varies it: rotation by position, color by row, size by distance from the center. A `<pattern>` element in `<defs>` repeats a tile as a fill.
- **Abstract and generative pieces** (rings, flow fields, packings): a rule in a script, applied many times, with seeded randomness.
- **Data art** (a year of commits as dots, a playlist as rings): an art piece whose shapes encode real values. Say in the description what each shape means.

### Detail and line

- Draw lines at one or two widths for the whole piece: 1.5–2px for outlines, 1px for detail. Round caps and joins read softer.
- Outlines in `--color-text` at 60–80% opacity sit well on both backgrounds.
- Large flat areas carry the color; small details carry the contrast.
- Text is rare in art. When a piece has a caption or a label, it is 12–14px in the interface font, in sentence case, in a quiet area of the piece.

### Composition

1. Choose one focal point, off center (about one third in from an edge), and give it the accent or the strongest color.
2. Lay down the large shapes first: the background, the horizon, the main form. Then the middle layer, then the details.
3. Leave quiet space around the focal point. Fill the rest with texture at low contrast.
4. Repeat a small set of shapes and sizes, with variation in size, rotation and opacity.
5. Keep every shape inside the view, or clip it deliberately with the edge of the piece.

### Generative pieces

- Seed randomness with a small generator, so the piece looks the same each time that it loads:
  `function rng(seed) { return () => ((seed = (seed * 16807) % 2147483647) - 1) / 2147483646; }`
- Common forms: grids of varied cells, radial bursts, concentric rings, circle packing, flow fields that move particles along an angle from a noise function, L-systems for plants, and tilings.
- Keep the shape count proportional: an SVG of up to about 3,000 elements stays smooth; use a canvas for more.

### Canvas

- Size the canvas to its container and to `devicePixelRatio`, so it stays sharp: set `canvas.width = clientWidth * dpr` and `canvas.height = clientHeight * dpr`, then `ctx.scale(dpr, dpr)`.
- Give the canvas its height in CSS (`style="width: 100%; height: 300px; display: block"`), with `role="img"` and an `aria-label` that describes the picture.
- Colors are CSS strings, as in CSS: variables, `color-mix()`, `light-dark()`, and tone variables when the canvas sits in a `tone-N` element, such as `ctx.fillStyle = "var(--color-series-2)"`. The frame resolves them for the current mode.
- Redraw in `window.onyx.onThemeChange(draw)` and in a `ResizeObserver` on the canvas.
- Text on a canvas takes the font family from the theme: `` ctx.font = `500 14px ${onyx.theme.variables["--font-sans"]}` ``.

### Motion

- Motion is slow and smooth: a drift, a pulse, a rotation over several seconds. It shows how a thing behaves, or adds life to a scene.
- In SVG and HTML, animate `transform` and `opacity` with CSS `@keyframes`. Users who turn motion off see the end state as a still image: the frame holds CSS animations still.
- On a canvas, check `onyx.theme.reducedMotion` in the script: draw one still frame when it is true, and animate with `requestAnimationFrame` when it is false. Check it again in `onyx.onThemeChange`, so the canvas stops or starts when the user changes the setting.
- A long animation gets a Pause button.

### Example: a still scene in SVG

```svg
<svg viewBox="0 0 680 320" role="img">
  <title>Mountains at dusk</title>
  <desc>Three ridges of mountains fade into the distance under a low sun.</desc>
  <defs><clipPath id="frame"><rect width="680" height="320" rx="12"/></clipPath></defs>
  <g clip-path="url(#frame)">
  <rect width="680" height="320" style="fill: color-mix(in srgb, var(--color-series-8) 12%, var(--color-background))"/>
  <circle cx="470" cy="150" r="46" style="fill: var(--color-series-8); fill-opacity: 0.85"/>
  <circle cx="470" cy="150" r="72" style="fill: var(--color-series-8); fill-opacity: 0.12"/>
  <path d="M0 210 L90 150 L170 196 L260 128 L360 200 L450 156 L560 206 L680 150 V320 H0 Z" style="fill: color-mix(in srgb, var(--color-series-2) 30%, var(--color-background))"/>
  <path d="M0 250 L110 196 L210 240 L320 180 L430 246 L540 204 L680 252 V320 H0 Z" style="fill: color-mix(in srgb, var(--color-series-2) 60%, var(--color-background))"/>
  <path d="M0 290 L140 240 L250 278 L380 232 L500 286 L610 254 L680 276 V320 H0 Z" style="fill: var(--color-series-2)"/>
  <g style="stroke: var(--color-text); stroke-width: 1.5; fill: none; stroke-linecap: round; opacity: 0.6">
    <path d="M150 92 q6 -6 12 0 q6 -6 12 0"/>
    <path d="M196 74 q5 -5 10 0 q5 -5 10 0"/>
  </g>
  </g>
</svg>
```

### Example: a generated pattern

```html
<svg id="tiles" viewBox="0 0 680 280" width="100%" role="img" style="display: block">
  <title>Pattern of quarter circles</title>
  <desc>A grid of quarter circles in four theme colors, turned by a seeded rule, forms flowing curves.</desc>
</svg>
<script>
  function rng(seed) { return () => ((seed = (seed * 16807) % 2147483647) - 1) / 2147483646; }
  const random = rng(7);
  const size = 40, cols = 17, rows = 7;
  const colors = [2, 6, 1, 7].map((i) => `var(--color-series-${i})`);
  let shapes = "";
  for (let row = 0; row < rows; row++) {
    for (let col = 0; col < cols; col++) {
      const turn = Math.floor(random() * 4) * 90;
      const color = colors[(row + col) % colors.length];
      const opacity = (0.35 + random() * 0.65).toFixed(2);
      shapes += `<g transform="translate(${col * size + size / 2} ${row * size + size / 2}) rotate(${turn})">` +
        `<path d="M-20 -20 A40 40 0 0 1 20 20 L-20 20 Z" style="fill: ${color}; fill-opacity: ${opacity}"/></g>`;
    }
  }
  document.getElementById("tiles").insertAdjacentHTML("beforeend", shapes);
</script>
```

### Example: a generative canvas

```html
<canvas id="art" style="width: 100%; height: 300px; display: block; border-radius: var(--radius)" role="img" aria-label="Rings of dots in the theme colors, slowly turning"></canvas>
<div style="margin-top: 8px"><button type="button" id="play" hidden>Pause</button></div>
<script>
  const canvas = document.getElementById("art");
  const colors = [1, 2, 6, 7].map((i) => `var(--color-series-${i})`);
  const play = document.getElementById("play");
  let turn = 0, id = 0, ctx, w, h;
  function size() {
    const dpr = devicePixelRatio || 1;
    w = canvas.clientWidth; h = canvas.clientHeight;
    canvas.width = w * dpr; canvas.height = h * dpr;
    ctx = canvas.getContext("2d");
    ctx.scale(dpr, dpr);
    draw();
  }
  function draw() {
    ctx.clearRect(0, 0, w, h);
    for (let ring = 1; ring <= 12; ring++) {
      const count = ring * 10, radius = ring * 12;
      ctx.fillStyle = colors[ring % colors.length];
      ctx.globalAlpha = 1 - ring / 15;
      for (let i = 0; i < count; i++) {
        const a = (i / count) * Math.PI * 2 + ring * 0.3 + turn * (ring % 2 ? 1 : -1);
        ctx.beginPath();
        ctx.arc(w / 2 + Math.cos(a) * radius, h / 2 + Math.sin(a) * radius, 2.5, 0, Math.PI * 2);
        ctx.fill();
      }
    }
  }
  function frame() {
    turn += 0.002;
    draw();
    id = requestAnimationFrame(frame);
  }
  function run(on) {
    cancelAnimationFrame(id);
    id = on ? requestAnimationFrame(frame) : 0;
    play.textContent = on ? "Pause" : "Play";
  }
  function follow() {
    if (onyx.theme.reducedMotion) {
      run(false);
      play.hidden = true;
    } else if (play.hidden) {
      play.hidden = false;
      run(true);
    }
  }
  play.addEventListener("click", () => run(!id));
  size();
  follow();
  window.onyx.onThemeChange(() => {
    draw();
    follow();
  });
  new ResizeObserver(size).observe(canvas);
</script>
```

### Checklist

1. SVG for crisp scenes and patterns; canvas for many particles or per-frame motion.
2. One focal point, large shapes first, quiet space around the focus.
3. Colors from the series variables, tones, `color-mix()` or `light-dark()`; the piece reads in both modes.
4. Randomness is seeded.
5. Motion is slow, sits behind a reduced-motion check, and a long animation can pause.
6. The SVG or canvas has `role="img"` and a description.
