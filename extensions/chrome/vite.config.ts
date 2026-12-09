import { fileURLToPath } from "node:url";
import path from "node:path";
import tailwindcss from "@tailwindcss/vite";
import { defineConfig } from "vite";

const root = path.dirname(fileURLToPath(import.meta.url));
const web = path.resolve(root, "../../web");
const PAGES = ["popup", "options", "welcome", "panel", "newtab"];

export default defineConfig({
  plugins: [tailwindcss()],
  // Extension pages load from chrome-extension://<id>/ui/pages/, so assets use relative URLs.
  base: "./",
  // The manifest loads the icons from public/ directly.
  publicDir: false,
  resolve: {
    alias: [
      { find: /^@opal\/(.*)$/, replacement: `${web}/lib/opal/src/$1` },
      { find: /^@\/(.*)$/, replacement: `${path.resolve(root, "src/ui")}/$1` },
      {
        find: /^@radix-ui\/react-tooltip$/,
        replacement: `${web}/node_modules/@radix-ui/react-tooltip`,
      },
    ],
    dedupe: ["react", "react-dom"],
  },
  build: {
    outDir: "ui",
    emptyOutDir: true,
    target: "chrome120",
    // The extension CSP forbids inline scripts, and Chrome needs no polyfill.
    modulePreload: { polyfill: false },
    rollupOptions: {
      // Radix ships "use client" directives for Next.js; they mean nothing here.
      onwarn(warning, warn) {
        if (warning.code === "MODULE_LEVEL_DIRECTIVE") return;
        warn(warning);
      },
      input: Object.fromEntries(
        PAGES.map((page) => [page, path.resolve(root, `pages/${page}.html`)])
      ),
    },
  },
});
