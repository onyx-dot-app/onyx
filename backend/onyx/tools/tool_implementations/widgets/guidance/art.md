## Module: art

Art covers illustrations, icons, patterns, generative pieces and decorative scenes.

### Approach

- Draw with SVG for crisp shapes at any width: `viewBox`, `width="100%"`, and shapes built from `<path>`, `<circle>`, `<rect>` and `<polygon>`.
- Use a canvas for thousands of particles or pixel effects. Size it to its container with `devicePixelRatio`, so it stays sharp.
- Generate repetition in a script: grids, radial patterns, L-systems, noise fields and tilings. A loop of a few lines can draw a rich piece and keeps the code small.
- Seed randomness with a small function (for example a mulberry32 generator), so the piece looks the same each time it loads.

### Color

- Build the palette from the theme: `--color-series-1` … `--color-series-8`, `--color-accent`, and `--color-text` for line work. The piece then fits Onyx in both modes.
- Vary opacity (`fill-opacity`, `globalAlpha`) and blend modes for depth instead of adding new colors.
- An art piece can fill its own frame with a background. Give it `border-radius: var(--radius)`, and use a theme color or a gradient between two series colors.
- A canvas reads colors with `getComputedStyle`; redraw it in `window.onyx.onThemeChange`.

### Composition

- Choose a focal point and leave quiet space around it.
- Use a limited set of shapes and sizes, and repeat them with variation.
- A wide format (about 2:1) fits the chat column best. A square piece is good at up to about 480 px high.

### Motion

- Animate with CSS (`@keyframes`) or `requestAnimationFrame`, with slow, smooth movement.
- Wrap motion in `@media (prefers-reduced-motion: no-preference) { … }`, or check `matchMedia` in script, so users who turn motion off see a still image.

```html
<canvas id="art" style="width:100%;height:280px;display:block;border-radius:var(--radius)" role="img" aria-label="Concentric rings of dots in the theme colors"></canvas>
<script>
  const canvas = document.getElementById("art");
  const css = (n) => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
  function draw() {
    const dpr = devicePixelRatio || 1, w = canvas.clientWidth, h = canvas.clientHeight;
    canvas.width = w * dpr; canvas.height = h * dpr;
    const ctx = canvas.getContext("2d");
    ctx.scale(dpr, dpr);
    const colors = [1, 2, 3, 4].map((i) => css(`--color-series-${i}`));
    for (let ring = 1; ring <= 12; ring++) {
      const count = ring * 10, radius = ring * 14;
      ctx.fillStyle = colors[ring % colors.length];
      ctx.globalAlpha = 1 - ring / 16;
      for (let i = 0; i < count; i++) {
        const a = (i / count) * Math.PI * 2 + ring * 0.3;
        ctx.beginPath();
        ctx.arc(w / 2 + Math.cos(a) * radius, h / 2 + Math.sin(a) * radius, 2.5, 0, Math.PI * 2);
        ctx.fill();
      }
    }
  }
  draw();
  window.onyx.onThemeChange(draw);
  new ResizeObserver(draw).observe(canvas);
</script>
```
