import { defineRule } from "@oxlint/plugins";
import type { ESTree } from "@oxlint/plugins";

export const noParentImportRule = defineRule({
  meta: {
    type: "suggestion",
    docs: { description: "Disallow `../` imports; use `@/` or `@opal/`." },
    messages: {
      parentImport:
        "`{{source}}` climbs with `../`. Import through `@/` for `src/` or `@opal/` for Opal.",
    },
  },
  createOnce(context) {
    const check = (source: ESTree.Node | null | undefined): void => {
      if (
        source?.type === "Literal" &&
        typeof source.value === "string" &&
        (source.value === ".." || source.value.startsWith("../"))
      ) {
        context.report({
          node: source,
          messageId: "parentImport",
          data: { source: source.value },
        });
      }
    };
    return {
      ImportDeclaration: (node) => check(node.source),
      ExportNamedDeclaration: (node) => check(node.source),
      ExportAllDeclaration: (node) => check(node.source),
      ImportExpression: (node) => check(node.source),
    };
  },
});
