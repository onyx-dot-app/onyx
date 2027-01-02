const {
  cpSync,
  existsSync,
  mkdirSync,
  readFileSync,
  readdirSync,
  writeFileSync,
} = require("node:fs");
const path = require("node:path");

// Visuals in chat load these libraries from /widget-libs/<name>. A saved
// visual names its path, so a path never changes; a new major version gets a
// new name. Each is a UMD build: a package and its file.
const WIDGET_LIBRARIES = {
  "chart.js": ["chart.js", "dist/chart.umd.min.js"],
  "d3.js": ["d3", "dist/d3.min.js"],
  // Chart.js's time scale needs a date adapter; this build bundles date-fns.
  "chartjs-adapter-date-fns.js": [
    "chartjs-adapter-date-fns",
    "dist/chartjs-adapter-date-fns.bundle.min.js",
  ],
  // The frame's own: it morphs a visual's document as the model writes it.
  "morphdom.js": ["morphdom", "dist/morphdom-umd.min.js"],
};

// The outline icon font, for compatibility with Claude models: its style
// sheet at /widget-libs/tabler-icons.css, and its font files in
// /widget-libs/tabler-icons/, which the style sheet names by that path.
const WIDGET_ICONS = {
  styles: "tabler-icons.css",
  fonts: "tabler-icons",
  package: "@tabler/icons-webfont",
  source: "dist/tabler-icons.min.css",
};

// The packages do not export their UMD files, so they resolve by path.
function widgetLibrarySource(name) {
  const [pkg, file] =
    name === WIDGET_ICONS.styles
      ? [WIDGET_ICONS.package, WIDGET_ICONS.source]
      : WIDGET_LIBRARIES[name];
  const source = require.resolve
    .paths(pkg)
    .map((directory) => path.join(directory, pkg, file))
    .find((candidate) => existsSync(candidate));
  if (!source) throw new Error(`Cannot find ${pkg}/${file}`);
  return source;
}

if (require.main === module) {
  const publicRoot = path.join(__dirname, "..", "public");

  const pdfjsRoot = path.dirname(require.resolve("pdfjs-dist/package.json"));
  const pdfjsVersion = require("pdfjs-dist/package.json").version;
  const pdfjsAssets = path.join(publicRoot, "pdfjs", pdfjsVersion);
  mkdirSync(pdfjsAssets, { recursive: true });
  for (const directory of ["cmaps", "standard_fonts", "wasm", "iccs"]) {
    cpSync(path.join(pdfjsRoot, directory), path.join(pdfjsAssets, directory), {
      recursive: true,
    });
  }
  cpSync(
    path.join(pdfjsRoot, "build/pdf.worker.min.mjs"),
    path.join(pdfjsAssets, "pdf.worker.min.mjs")
  );

  const widgetLibs = path.join(publicRoot, "widget-libs");
  mkdirSync(widgetLibs, { recursive: true });
  for (const name of Object.keys(WIDGET_LIBRARIES)) {
    cpSync(widgetLibrarySource(name), path.join(widgetLibs, name));
  }

  const { execFileSync } = require("node:child_process");
  const runtime = execFileSync(
    "bun",
    ["run", path.join(__dirname, "widgetFrame.ts")],
    { encoding: "utf8" }
  );
  writeFileSync(path.join(widgetLibs, "frame.js"), runtime);
  execFileSync(
    "bun",
    [
      "build",
      path.join(__dirname, "../src/lib/widgets/mermaid-frame.ts"),
      "--format=iife",
      "--minify",
      "--outfile",
      path.join(widgetLibs, "mermaid-frame.js"),
    ],
    { stdio: "inherit" }
  );
  const mermaid = path.join(widgetLibs, "mermaid-frame.js");
  writeFileSync(mermaid, runtime + readFileSync(mermaid, "utf8"));
  // The mobile app's frame for DIL answer cards.
  const cards = execFileSync(
    "bun",
    ["run", path.join(__dirname, "dilFrame.ts")],
    {
      encoding: "utf8",
      maxBuffer: 64 * 1024 * 1024,
    }
  );
  writeFileSync(path.join(widgetLibs, "dil-frame.js"), runtime + cards);

  const iconStyles = widgetLibrarySource(WIDGET_ICONS.styles);
  const iconFonts = path.join(widgetLibs, WIDGET_ICONS.fonts);
  mkdirSync(iconFonts, { recursive: true });
  // The outline weight only: its files have no weight or "filled" in the name.
  const sourceFonts = path.join(path.dirname(iconStyles), "fonts");
  for (const file of readdirSync(sourceFonts)) {
    if (/^tabler-icons\.[a-z0-9-]+\.woff2$/.test(file))
      cpSync(path.join(sourceFonts, file), path.join(iconFonts, file));
  }
  writeFileSync(
    path.join(widgetLibs, WIDGET_ICONS.styles),
    readFileSync(iconStyles, "utf8").replace(
      /url\((["']?)\.\/fonts\/([^"'?)]+)[^)]*\)/g,
      `url("./${WIDGET_ICONS.fonts}/$2")`
    )
  );
}

module.exports = { WIDGET_LIBRARIES, WIDGET_ICONS, widgetLibrarySource };
