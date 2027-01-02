import path from "node:path";
import postcss from "postcss";
import tailwind from "@tailwindcss/postcss";

// Builds the mobile app's card frame: the web card renderer, its styles and
// an in-page compute client, as one script after the frame runtime.
const web = path.join(import.meta.dir, "..");
const entry = path.join(web, "src/lib/widgets/dil-frame.tsx");

const build = await Bun.build({
  entrypoints: [entry],
  format: "iife",
  minify: true,
  target: "browser",
  // QuickJS reads its script URL, which a classic script does not have.
  // Next.js modules that Opal imports read build settings from process.env.
  define: {
    "process.env.NODE_ENV": '"production"',
    "process.env": "{}",
    "import.meta.url": '"about:blank"',
  },
  plugins: [
    {
      name: "card-frame",
      setup(bundler) {
        // The frame's policy blocks workers, so compute runs on the page.
        bundler.onResolve({ filter: /^@onyx-ai\/dil\/computeClient$/ }, () => ({
          path: path.join(web, "lib/dil/src/inlineComputeClient.ts"),
        }));
        // Only the messages that the card renderer reads.
        bundler.onLoad(
          { filter: /\/i18n\/messages\/en\.json$/ },
          async (file) => {
            const { chat, devMode } = await Bun.file(file.path).json();
            const { calculator, widget } = chat.messages;
            return {
              contents: JSON.stringify({
                chat: { messages: { calculator, widget } },
                devMode,
              }),
              loader: "json",
            };
          }
        );
        // Styles come from the Tailwind build below.
        bundler.onLoad({ filter: /\.css$/ }, () => ({
          contents: "",
          loader: "js",
        }));
      },
    },
  ],
});
if (!build.success) {
  for (const log of build.logs) console.error(log);
  process.exit(1);
}
const script = await build.outputs[0]!.text();

const input = path.join(web, "src/lib/widgets/dil-frame.css");
const { css } = await postcss([tailwind()]).process(
  await Bun.file(input).text(),
  { from: input }
);
const style = `(function(){var s=document.createElement("style");s.textContent=${JSON.stringify(css).replace(/</g, "\\u003c")};document.head.appendChild(s)})();`;
process.stdout.write(style + script);
