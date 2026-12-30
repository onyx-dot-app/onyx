/**
 * @jest-environment node
 */
import { spawnSync } from "child_process";
import { mkdtempSync, readFileSync, writeFileSync } from "fs";
import { tmpdir } from "os";
import { join, resolve } from "path";
import {
  WIDGET_ICON_STYLES,
  WIDGET_LIBRARY_PATH,
  compatibleWidgetCode,
} from "@onyx-ai/shared/widgets";

// The agent's artifact skill checks a page before it publishes it. The
// checker must agree with the frame that runs the page.
const SKILL = resolve(
  __dirname,
  "../../../../../backend/onyx/skills/builtin/artifact"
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

describe("the artifact skill's checker", () => {
  test("passes the skill's own example page without a warning", () => {
    const { status, output } = check(join(SKILL, "template.html"));
    expect(output.trim()).toMatch(/^ok: template\.html is \d+ KB\.$/);
    expect(status).toBe(0);
  });

  test("passes the skill's saved data example without a warning", () => {
    const example = /## Saved data[\s\S]*?```html\n([\s\S]*?)```/.exec(
      readFileSync(join(SKILL, "SKILL.md"), "utf8")
    )?.[1];
    expect(example).toContain("onyx.data.set(");
    const { status, output } = checkPage(example ?? "");
    expect(output.trim()).toMatch(/^ok: page\.html is \d+ KB\.$/);
    expect(status).toBe(0);
  });

  test("passes a page in the page look, with tabs, without a warning", () => {
    const { status, output } = check(
      resolve(
        __dirname,
        "../../../../src/lib/widgets/__fixtures__/hosted-page-tabs.html"
      )
    );
    expect(output.trim()).toMatch(/^ok: hosted-page-tabs\.html is \d+ KB\.$/);
    expect(status).toBe(0);
  });

  test("passes the skill's page layout example without a warning", () => {
    const example = /## Page layout[\s\S]*?```html\n([\s\S]*?)```/.exec(
      readFileSync(join(SKILL, "SKILL.md"), "utf8")
    )?.[1];
    expect(example).toContain('role="tablist"');
    const { status, output } = checkPage(example ?? "");
    expect(output.trim()).toMatch(/^ok: page\.html is \d+ KB\.$/);
    expect(status).toBe(0);
  });

  test("passes the skill's data request example without a warning", () => {
    const example = /## Data requests[\s\S]*?```html\n([\s\S]*?)```/.exec(
      readFileSync(join(SKILL, "SKILL.md"), "utf8")
    )?.[1];
    expect(example).toContain('onyx.request("open_issues")');
    const { status, output } = checkPage(example ?? "");
    expect(output.trim()).toMatch(/^ok: page\.html is \d+ KB\.$/);
    expect(status).toBe(0);
  });

  test("refuses a tab that the frame cannot run", () => {
    const { status, output } = checkPage(`
      <div role="tablist" aria-label="Views">
        <button type="button" role="tab" aria-controls="one" aria-selected="true">One</button>
        <button type="button" role="tab" aria-controls="missing">Two</button>
        <button type="button" role="tab">Three</button>
        <a role="tab" aria-controls="one">Four</a>
      </div>
      <section role="tabpanel" id="one"></section>`);
    expect(status).toBe(1);
    expect(output.match(/^error:/gm)).toHaveLength(3);
    expect(output).toContain("line 4: this tab shows no panel");
    expect(output).toContain("line 5: this tab shows no panel");
    expect(output).toContain(
      'line 6: a tab is a <button type="button" role="tab">'
    );
  });

  test("warns about a chart that comes before the chart theme in the text, and refuses a page without the theme", () => {
    const charts = (theme: string) =>
      checkPage(`<canvas id="c"></canvas>
        <script src="/widget-libs/chart.js"></script>
        <script>
          function draw() { return new Chart(document.getElementById("c"), {}); }
          ${theme}
          draw();
        </script>`);
    const late = charts("onyx.applyChartTheme(Chart);");
    expect(late.status).toBe(0);
    expect(late.output).toContain(
      "warning: line 4: call onyx.applyChartTheme(Chart) once before the first chart"
    );
    const none = charts("");
    expect(none.status).toBe(1);
    expect(none.output).toContain(
      "error: line 4: call onyx.applyChartTheme(Chart) once before the first chart"
    );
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
      <iframe src="data:text/html,hello"></iframe>
      <form action="/save"><button>Save</button></form>
      <p data-id="total"></p>
      <button type="button" onclick="fetch('/more')">More</button>
      <script type="application/json">{"a": 1,}</script>
      <script src="/widget-libs/chart.js"></script>
      <script>
        fetch("/api/data");
        localStorage.setItem("k", "v");
        new Chart(canvas, {});
        onyx.applyChartTheme(Chart);
        location.href = "https://example.com";
        sendPrompt("more");
        const glob = "src/*.js"; import("./more.js");
        document.getElementById("missing").textContent = "";
        window.open("https://example.com");
        document.body.addEventListener("submit", () => {});
        document.getElementById("total").textContent = "";
      </script>
      <script src="/widget-libs/d3.js">const unused = 1;</script>
      <script>const broken = ;</script>
      <link rel="stylesheet" href="/widget-libs/tailwind.css">`);
    expect(status).toBe(1);
    for (const problem of [
      "the linked file https://cdn.example.com/app.css does not load",
      "the linked file /widget-libs/tailwind.css does not load",
      "<img> cannot load https://example.com/logo.png",
      "<iframe> cannot load data:text/html,hello",
      "line 5: a form does not submit in a published artifact",
      "line 7: fetch does not work in a published artifact",
      "line 20: a form does not submit in a published artifact",
      'no element has the id "total"',
      "window.open opens nothing",
      "the JSON data does not parse",
      "fetch does not work in a published artifact",
      "Browser storage throws in a published artifact. Keep state in script variables, or in the page's saved data with onyx.data.",
      "call onyx.applyChartTheme(Chart) once before the first chart",
      "A page that navigates stops",
      "sendPrompt does nothing in a published artifact",
      "import does not load another",
      'no element has the id "missing"',
      "the code inside a script that has src does not run",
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
        .mine { color: light-dark(rgb(1 2 3), rgb(4 5 6)); white-space: nowrap; }
        .page a { background: white; }
        .pill { border-radius: 4px; }
        .my-list .pill.dashed { margin: 0; }
        .my-list .pill.mine { margin: 0; }
        .mine::before { background: url( "data:image/png;base64,AAAA" ); }
      </style>
      <script type="application/json">{"note": "<!-- kept", "more": "-->", "html": "<img src='https://example.com/a.png'>"}</script>
      <p style="color:
#00ff00">Two</p>
      <link rel="stylesheet" href="${WIDGET_LIBRARY_PATH}${WIDGET_ICON_STYLES}">
      <form><img src="data:image/png;base64,AAAA" alt=""></form>
      <p id="note"></p>
      <script src="/widget-libs/chart.js"></script>
      <script>
        // no fetch here, and no alert (all data is inline)
        const importance = "Press OK to confirm (optional)";
        const markup = \`<p>Please confirm (once)
          and prompt (twice)</p>\`;
        const picture = \`<img src="\${importance}">\`;
        const office = {};
        office.location = "Berlin";
        location.hash = "#notes";
        window.onyx?.applyChartTheme?.(Chart);
        new Chart(document.getElementById("note"), {});
        document.getElementById("note").textContent = importance;
        document.body.append(document.createElement("p")).setAttribute("id", "made");
        document.getElementById("made").textContent = importance;
      </script>`);
    expect(status).toBe(0);
    expect(output).toContain(
      'the rule for ".page table" changes the Onyx look'
    );
    expect(output).toContain("the fixed color #ff0000 in a style rule");
    expect(output).toContain("the fixed color white in a style rule");
    expect(output).toContain(
      "line 15: the fixed color #00ff00 in a style attribute"
    );
    expect(output).toContain('the rule for ".pill" changes the Onyx look');
    expect(output).toContain(
      'the rule for ".my-list .pill.dashed" changes the Onyx look'
    );
    expect(output.match(/^warning:/gm)).toHaveLength(6);
    expect(output).not.toContain("error:");
  });
});
