/**
 * @jest-environment node
 */
import { spawnSync } from "child_process";
import { mkdtempSync, writeFileSync } from "fs";
import { tmpdir } from "os";
import { join, resolve } from "path";
import { compatibleWidgetCode } from "@onyx-ai/shared/widgets";

// The agent's hosted-page skill checks a page before it publishes it. The
// checker must agree with the frame that runs the page.
const SKILL = resolve(
  __dirname,
  "../../../../../backend/onyx/skills/builtin/hosted-page"
);
const CHECKER = join(SKILL, "scripts/check_page.js");
const ORIGIN = "https://onyx.example.com";

function check(file: string): { status: number | null; output: string } {
  const run = spawnSync(process.execPath, [CHECKER, file], {
    encoding: "utf8",
  });
  return { status: run.status, output: run.stdout + run.stderr };
}

function checkPage(body: string): { status: number | null; output: string } {
  const file = join(mkdtempSync(join(tmpdir(), "hosted-page-")), "page.html");
  writeFileSync(
    file,
    `<!DOCTYPE html><title>T</title><main class="page"><h1>T</h1>${body}</main>`
  );
  return check(file);
}

const scriptTag = (src: string) => `<script src="${src}"></script>`;

describe("the hosted-page skill's checker", () => {
  test("passes the skill's own example page without a warning", () => {
    const { status, output } = check(join(SKILL, "template.html"));
    expect(output.trim()).toMatch(/^ok: template\.html is \d+ KB\.$/);
    expect(status).toBe(0);
  });

  test("accepts the library addresses that the frame points at its copies, and no other", () => {
    for (const src of [
      "/widget-libs/chart.js",
      "/widget-libs/chartjs-adapter-date-fns.js",
      "/widget-libs/d3.js",
      "https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.min.js",
      "https://unpkg.com/chart.js",
      "https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.1/chart.umd.min.js",
      "https://cdn.jsdelivr.net/npm/chartjs-adapter-date-fns@3",
      "https://cdn.jsdelivr.net/npm/d3@7",
      "https://cdnjs.cloudflare.com/ajax/libs/d3/7.9.0/d3.min.js",
      "https://d3js.org/d3.v7.min.js",
      "https://cdn.jsdelivr.net/npm/chart.js-plugin-labels",
      "https://cdn.tailwindcss.com",
    ]) {
      const loads = compatibleWidgetCode(scriptTag(src), ORIGIN).includes(
        `${ORIGIN}/widget-libs/`
      );
      const refused = checkPage(scriptTag(src)).output.includes(
        "does not load"
      );
      expect({ src, refused }).toEqual({ src, refused: !loads });
    }
  });

  test("names what a page cannot do", () => {
    const { status, output } = checkPage(`
      <link rel="stylesheet" href="https://cdn.example.com/app.css">
      <img src="https://example.com/logo.png">
      <script type="application/json">{"a": 1,}</script>
      <script src="/widget-libs/chart.js"></script>
      <script>
        fetch("/api/data");
        localStorage.setItem("k", "v");
        new Chart(canvas, {});
        onyx.applyChartTheme(Chart);
        location.href = "https://example.com";
        sendPrompt("more");
      </script>
      <script>const broken = ;</script>`);
    expect(status).toBe(1);
    for (const problem of [
      "the linked file https://cdn.example.com/app.css does not load",
      "<img> cannot load https://example.com/logo.png",
      "the JSON data does not parse",
      "fetch does not work in a hosted page",
      "Browser storage throws in a hosted page",
      "call onyx.applyChartTheme(Chart) once before the first chart",
      "A page that navigates stops",
      "sendPrompt does nothing in a hosted page",
      "the script has a syntax error",
    ])
      expect(output).toContain(problem);
  });

  test("warns about styles that leave the Onyx look, and only those", () => {
    const { status, output } = checkPage(`
      <style>
        #feed { margin: 0; }
        .deal-table { width: 100%; }
        .page table { color: #ff0000; }
        .mine { color: light-dark(#111111, #eeeeee); }
      </style>
      <script>
        // no fetch here, and no alert (all data is inline)
        const note = "Press OK to confirm (optional)";
      </script>`);
    expect(status).toBe(0);
    expect(output).toContain(
      'the rule for ".page table" changes the Onyx look'
    );
    expect(output).toContain("the fixed color #ff0000 in a style rule");
    expect(output.match(/^warning:/gm)).toHaveLength(2);
    expect(output).not.toContain("error:");
  });
});
