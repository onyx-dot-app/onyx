var merge = require("lodash/merge");
var path = require("path");
var fs = require("fs");
var { createRequire } = require("module");

const baseThemes = require("./tailwind-themes/tailwind.config.js");

let customThemes = null;

const themeName = process.env.NEXT_PUBLIC_THEME || "default";
const customThemePath = path.join(
  __dirname,
  "tailwind-themes/custom",
  themeName,
  "tailwind.config.js"
);

if (fs.existsSync(customThemePath)) {
  const dynamicRequire = createRequire(__filename);
  customThemes = dynamicRequire(customThemePath);
}

/** @type {import('tailwindcss').Config} */
module.exports = customThemes ? merge(baseThemes, customThemes) : baseThemes;
