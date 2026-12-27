// Renders the Onyx mark and wordmark from Opal into the two PNGs that the
// backend's emails embed. Email clients do not show SVG.
// Run from web/: bun tools/email-logos.tsx
import { chromium } from "@playwright/test";
import { renderToStaticMarkup } from "react-dom/server";
import { varsDark, varsLight } from "@onyx-ai/shared/native";
import SvgOnyxLogoWordmark from "@opal/logos/onyx-logo-wordmark";

const OUT_DIR = new URL("../../backend/static/images/", import.meta.url);
// The emails show the logo 24px high; the file is twice that for sharp screens.
const SHAPE_HEIGHT_PX = 22;
const PADDING_PX = 1;
const SCALE = 2;
// A faint white edge keeps the dark logo readable when a phone client darkens
// the email but leaves images alone. It cannot be seen on a light card.
const HALO =
  "drop-shadow(0 0 0.5px rgba(255,255,255,0.6)) drop-shadow(0 0 1px rgba(255,255,255,0.5))";

const LOGOS = [
  {
    file: "email-logo-light.png",
    color: varsLight["--theme-primary-05"],
    filter: HALO,
  },
  {
    file: "email-logo-dark.png",
    color: varsDark["--theme-primary-05"],
    filter: "none",
  },
];

const markup = renderToStaticMarkup(
  <SvgOnyxLogoWordmark size={SHAPE_HEIGHT_PX} />
);
// The installed Google Chrome, so the script needs no browser download.
const browser = await chromium.launch({ channel: "chrome" });
const page = await browser.newPage({ deviceScaleFactor: SCALE });
for (const logo of LOGOS) {
  await page.setContent(
    `<style>
      body { margin: 0; background: transparent; }
      #logo { display: inline-flex; padding: ${PADDING_PX}px; --theme-primary-05: ${logo.color}; filter: ${logo.filter}; }
      #logo > div { display: flex; align-items: center; }
    </style>
    <div id="logo">${markup}</div>`
  );
  await page.locator("#logo").screenshot({
    path: new URL(logo.file, OUT_DIR).pathname,
    omitBackground: true,
  });
}
await browser.close();
