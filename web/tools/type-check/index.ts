import { spawn } from "node:child_process";
import { once } from "node:events";
import { writeFileSync } from "node:fs";
import { availableParallelism } from "node:os";
import { relative, resolve, sep } from "node:path";
import { parseArgs } from "node:util";

import {
  isAsExpression,
  isIdentifier,
  isNonNullExpression,
  isParenthesizedTypeNode,
  isPrivateIdentifier,
  isTypeAssertion,
  SyntaxKind,
} from "typescript/unstable/ast";
import type { Node } from "typescript/unstable/ast";
import { API, TypeFlags } from "typescript/unstable/async";
import type { Checker, Program } from "typescript/unstable/async";

// Type-checks web/ with TypeScript 7. With --output, it also measures type
// coverage: the share of identifiers whose type is not `any`, with each type
// cast and non-null assertion counted as one more uncovered item.
// `ods type-coverage typescript` groups the per-file counts into directories
// and gates them against .type-coverage-baseline.yaml.

interface FileCount {
  file: string;
  correct: number;
  total: number;
}

const { values } = parseArgs({
  options: { output: { type: "string" } },
});

const root = process.cwd();
const configFile = resolve(root, "tsconfig.types.json");

// These files are type-checked but not measured.
// - .next/dev/types exists only after `next dev`, so counting it would change
//   the rows between machines.
// - lib/ holds workspace packages that tsconfig.types.json excludes. Only the
//   files web/ imports are in the program, so the rows would move with imports.
// - Tests and their helpers are not gated.
const UNMEASURED =
  /^(node_modules|\.next|lib)\/|(^|\/)(tests|__tests__)\/|\.(test|spec)\.[cm]?[jt]sx?$/;

// `tsc` checks with several threads and reuses its .tsbuildinfo file. The API
// has neither, so it runs only when the caller asks for the coverage.
const [typed, files] = await Promise.all([
  typeCheck(),
  values.output === undefined ? undefined : measureCoverage(),
]);
if (!typed) {
  process.exitCode = 1;
} else if (values.output !== undefined) {
  writeFileSync(values.output, `${JSON.stringify({ files }, null, 2)}\n`);
} else {
  console.log("No type errors.");
}

async function typeCheck(): Promise<boolean> {
  const tsc = spawn(
    resolve(root, "node_modules/.bin/tsc"),
    ["--project", configFile, "--pretty", "false"],
    { cwd: root, stdio: "inherit" }
  );
  const [code] = await once(tsc, "exit");
  return code === 0;
}

async function measureCoverage(): Promise<FileCount[]> {
  const api = new API({ cwd: root });
  try {
    const snapshot = await api.updateSnapshot({ openProjects: [configFile] });
    const project = snapshot.getProject(configFile);
    if (project === undefined) {
      throw new Error(`${configFile} did not load`);
    }
    return await measure(project.program, project.checker);
  } finally {
    await api.close();
  }
}

async function measure(
  program: Program,
  checker: Checker
): Promise<FileCount[]> {
  const pending = (await program.getSourceFileNames()).filter(
    (name) => !UNMEASURED.test(toKey(name)) && !toKey(name).startsWith("..")
  );
  const files: FileCount[] = [];

  async function worker(): Promise<void> {
    for (let name = pending.pop(); name !== undefined; name = pending.pop()) {
      const counts = await countFile(program, checker, name);
      if (counts !== undefined) files.push(counts);
    }
  }
  await Promise.all(Array.from({ length: availableParallelism() }, worker));

  return files.sort((a, b) => (a.file < b.file ? -1 : a.file > b.file ? 1 : 0));
}

async function countFile(
  program: Program,
  checker: Checker,
  name: string
): Promise<FileCount | undefined> {
  const sourceFile = await program.getSourceFile(name);
  if (sourceFile === undefined) {
    return undefined;
  }

  const nodes: Node[] = [];
  let casts = 0;
  const visit = (node: Node): void => {
    if (
      isIdentifier(node) ||
      isPrivateIdentifier(node) ||
      node.kind === SyntaxKind.ThisKeyword
    ) {
      nodes.push(node);
    } else if (isAsExpression(node) || isTypeAssertion(node)) {
      // A cast overrides the checker, so it counts as uncovered. `as const`
      // only narrows literals and `as unknown` only widens, so they are safe.
      let type = node.type;
      while (isParenthesizedTypeNode(type)) type = type.type;
      const target = type.getText(sourceFile);
      if (target !== "const" && target !== "unknown") casts++;
    } else if (isNonNullExpression(node)) {
      // `x!` removes null and undefined without a check, so it is a cast too.
      casts++;
    }
    node.forEachChild(visit);
  };
  sourceFile.forEachChild(visit);

  let correct = 0;
  let total = casts;
  const types =
    nodes.length === 0 ? [] : await checker.getTypeAtLocation(nodes);
  for (const type of types) {
    // Unresolved names, type reference names and JSX tag names get the error
    // type. It is not an `any` the code wrote, so it does not count.
    if (type === undefined || type.isErrorType()) continue;
    total++;
    if ((type.flags & TypeFlags.Any) === 0) correct++;
  }
  return { file: toKey(name), correct, total };
}

function toKey(fileName: string): string {
  return relative(root, fileName).split(sep).join("/");
}
