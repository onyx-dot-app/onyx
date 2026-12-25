import { spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";

const webDir = resolve(__dirname, "../../../..");

const RULES = {
  opal: ["no-theme-bypass-classes", "no-template-class-name"],
  style: [
    "component-function-declaration",
    "no-duplicate-api-type",
    "no-hardcoded-locale",
    "no-parent-import",
  ],
};

function lint(filename: string, source: string): string[] {
  const cwd = mkdtempSync(join(tmpdir(), "onyx-oxlint-test-"));
  try {
    const config = {
      jsPlugins: Object.keys(RULES).map((name) => ({
        name,
        specifier: join(webDir, `tools/oxlint/${name}/index.ts`),
      })),
      rules: Object.fromEntries(
        Object.entries(RULES).flatMap(([plugin, rules]) =>
          rules.map((rule) => [`${plugin}/${rule}`, "error"])
        )
      ),
    };
    writeFileSync(join(cwd, ".oxlintrc.json"), JSON.stringify(config));
    mkdirSync(join(cwd, dirname(filename)), { recursive: true });
    writeFileSync(join(cwd, filename), source);
    const result = spawnSync(
      join(webDir, "node_modules/.bin/oxlint"),
      ["--format", "json", filename],
      { cwd, encoding: "utf8" }
    );
    if (!result.stdout) throw result.error ?? new Error(result.stderr);
    const report: {
      diagnostics: { code: string; labels: { span: { line: number } }[] }[];
    } = JSON.parse(result.stdout);
    return report.diagnostics
      .map(({ code, labels }) => {
        const match = /^([\w-]+)\(([\w-]+)\)$/.exec(code);
        return {
          line: labels[0]?.span.line,
          plugin: match?.[1],
          rule: match?.[2],
        };
      })
      .filter(({ plugin }) => plugin !== undefined && plugin in RULES)
      .map(({ line, plugin, rule }) => `${line} ${plugin}/${rule}`)
      .sort((a, b) => parseInt(a) - parseInt(b));
  } finally {
    rmSync(cwd, { recursive: true });
  }
}

test("flags class names that bypass the token themes", () => {
  expect(
    lint(
      "src/Example.tsx",
      `export function Example({ on }: { on: boolean }) {
  return (
    <>
      <p className="text-01 dark:text-white" />
      <p className={cn("bg-gray-100", on && "hover:border-blue-600/50")} />
      <p className="bg-background-neutral-01 text-02 border-01" />
      <p className={\`text-01 \${on ? "a" : "b"}\`} />
      <p className={\`text-01\`} />
    </>
  );
}
`
    )
  ).toEqual([
    "4 opal/no-theme-bypass-classes",
    "5 opal/no-theme-bypass-classes",
    "5 opal/no-theme-bypass-classes",
    "7 opal/no-template-class-name",
  ]);
});

test("flags parent imports, fixed locales and arrow components", () => {
  expect(
    lint(
      "src/lib/example/Example.tsx",
      `import { a } from "../shared/a";
import { b } from "./b";
import { c } from "@/lib/c";
export { d } from "../d";
const formatted = new Date().toLocaleDateString("en-US");
const speechLanguage = { code: "fr-FR" };
const price = new Intl.NumberFormat(["de-DE"]).format(1);
export const Card = () => <div>{a}</div>;
export const Helper = () => a + b;
export function Panel() {
  const Row = function () {
    return <span />;
  };
  return <Row />;
}
`
    )
  ).toEqual([
    "1 style/no-parent-import",
    "4 style/no-parent-import",
    "5 style/no-hardcoded-locale",
    "7 style/no-hardcoded-locale",
    "8 style/component-function-declaration",
    "11 style/component-function-declaration",
  ]);
});

test("checks indirect JSX classes and direct Intl calls", () => {
  expect(
    lint(
      "src/Example.tsx",
      `import { memo as remember } from "react";
export function Example({ on }: { on: boolean }) {
  const cell = \`base \${on ? "a" : "b"}\`;
  return <>
    <div className={cell} />
    <div className={on ? \`on \${cell}\` : "off"} />
    <div className={on && \`on \${cell}\`} />
    <div className={cn(cell)} />
    <div className={on ? "on" : "off"} />
  </>;
}
const price = Intl.NumberFormat("de-DE").format(1);
const Wrapped = remember(() => <div />);
const Factory = wrap(() => <div />);
`
    )
  ).toEqual([
    "5 opal/no-template-class-name",
    "6 opal/no-template-class-name",
    "7 opal/no-template-class-name",
    "12 style/no-hardcoded-locale",
    "13 style/component-function-declaration",
  ]);
});

test("checks returned JSX lists and bare parent imports without flagging locale tags", () => {
  expect(
    lint(
      "src/Example.tsx",
      `import { parent } from "..";
const Rows = ({ rows }) => rows.map((row) => <div>{row}</div>);
const Panel = ({ rows }) => {
  return rows.length ? rows.map((row) => <div>{row}</div>) : null;
};
const Helper = ({ rows }) => {
  const unused = rows.map((row) => <div>{row}</div>);
  return rows.length;
};
const locale = new Intl.Locale("en-US");
const items = new Intl.ListFormat("en-US");
`
    )
  ).toEqual([
    "1 style/no-parent-import",
    "2 style/component-function-declaration",
    "3 style/component-function-declaration",
    "11 style/no-hardcoded-locale",
  ]);
});

test("follows local theme constants and React module wrappers", () => {
  expect(
    lint(
      "src/Example.tsx",
      `import React from "react";
import * as ReactModule from "react";
const themeClasses = "dark:bg-background-neutral-01 bg-white";
const classes = themeClasses;
const first = second;
const second = first;
export function Example() {
  return <><div className={classes} /><div className={first} /></>;
}
const Memoized = React.memo(() => <div />);
const Forwarded = ReactModule.forwardRef(() => <div />);
function Unrelated(React) {
  const Wrapped = React.memo(() => <div />);
  return <Wrapped />;
}
`
    )
  ).toEqual([
    "8 opal/no-theme-bypass-classes",
    "8 opal/no-theme-bypass-classes",
    "10 style/component-function-declaration",
    "11 style/component-function-declaration",
  ]);
});

test("sees through type wrappers and ignores values that cannot render", () => {
  expect(
    lint(
      "src/Example.tsx",
      `import React from "react";
const asserted = "bg-red-500" as const;
const replaced = "bg-white".replace("bg-white", "bg-background-neutral-01");
const fallback = "bg-red-500";
export function Example({ extra }: { extra: string }) {
  return (
    <>
      <div className={asserted} />
      <div className={replaced} />
      <div className={fallback && "text-text-01"} />
      <div className={(\`text-text-01 \${extra}\` as string)} />
      <div className={("text-text-01" as string)} />
    </>
  );
}
const Card = React.memo(React.forwardRef(() => <div />));
const Named = React.memo(React.forwardRef(function Named() {
  return <div />;
}));
const Options = (rows: { id: number }[]) =>
  rows.map((row) => ({ label: <span />, value: row.id }));
`
    )
  ).toEqual([
    "8 opal/no-theme-bypass-classes",
    "11 opal/no-template-class-name",
    "16 style/component-function-declaration",
  ]);
});

test("uses generated API models for duplicate declarations and renamed packets", () => {
  expect(
    lint(
      "src/models.ts",
      `interface CapUsage { limit: number; used: number }
type ExecOutputDelta = { type: "exec_output_delta"; text: string };
interface MessageDelta extends BaseObj { content: string; type: 'message_delta' }
interface SSOProviderHandoffResponse { linked_users: number; renamed_users: number; stranded_user_emails: string[] }
interface LocalUsage { used: number; limit: number }
interface AdminBanner { title: string }
interface Extended extends CapUsage { limit: number; used: number }
type Snapshot = Pick<CapUsage, "used">;
type WithSelection = CapUsage & { selected: boolean };
interface ExecOutputDeltaWithSelection { text?: string; type: "exec_output_delta" }
interface LocalDelta { type: "exec_output_delta"; text: string; synthetic: boolean }`
    )
  ).toEqual([
    "1 style/no-duplicate-api-type",
    "2 style/no-duplicate-api-type",
    "3 style/no-duplicate-api-type",
    "4 style/no-duplicate-api-type",
  ]);
});
