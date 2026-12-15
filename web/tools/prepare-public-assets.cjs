const { cpSync, existsSync, mkdirSync } = require("node:fs");
const path = require("node:path");

// Visuals in chat load these libraries from /widget-libs/<name>. A saved
// visual names its path, so a path never changes; a new major version gets a
// new name. Each is a UMD build: a package and its file.
const WIDGET_LIBRARIES = {
  "chart.js": ["chart.js", "dist/chart.umd.min.js"],
  "d3.js": ["d3", "dist/d3.min.js"],
  // The frame's own: it morphs a visual's document as the model writes it.
  "morphdom.js": ["morphdom", "dist/morphdom-umd.min.js"],
};

// The packages do not export their UMD files, so they resolve by path.
function widgetLibrarySource(name) {
  const [pkg, file] = WIDGET_LIBRARIES[name];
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
}

module.exports = { WIDGET_LIBRARIES, widgetLibrarySource };
