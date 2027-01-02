import { defineRule } from "@oxlint/plugins";

import type { ESTree, Scope, SourceCode, Variable } from "@oxlint/plugins";

const effectHooks = new Set([
  "useEffect",
  "useLayoutEffect",
  "useInsertionEffect",
]);

function resolveVariable(
  sourceCode: SourceCode,
  identifier: ESTree.IdentifierReference
): Variable | null {
  let scope: Scope | null = sourceCode.getScope(identifier);
  while (scope !== null) {
    const variable = scope.set.get(identifier.name);
    if (variable !== undefined) return variable;
    scope = scope.upper;
  }
  return null;
}

/** The name React exports it under, so `{ useEffect as run }` reads as `useEffect`. */
function calledName(
  sourceCode: SourceCode,
  identifier: ESTree.IdentifierReference
): string {
  const variable = resolveVariable(sourceCode, identifier);
  for (const definition of variable?.defs ?? []) {
    if (
      definition.type === "ImportBinding" &&
      definition.node.type === "ImportSpecifier" &&
      definition.parent?.type === "ImportDeclaration" &&
      definition.parent.source.value === "react"
    ) {
      const imported = definition.node.imported;
      return imported.type === "Identifier" ? imported.name : imported.value;
    }
  }
  return identifier.name;
}

function memberName(callee: ESTree.MemberExpression): string | undefined {
  const { property } = callee;
  if (!callee.computed) {
    return property.type === "Identifier" ? property.name : undefined;
  }
  return property.type === "Literal" && typeof property.value === "string"
    ? property.value
    : undefined;
}

export const noUnreasonedStateSyncRule = defineRule({
  meta: {
    type: "suggestion",
    docs: {
      description: "Require a reason for each React effect.",
    },
    messages: {
      effect:
        "Derive values in render and act in event handlers. If this effect syncs with something outside React, explain what it syncs with using `// oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- <why>`.",
    },
  },
  createOnce(context) {
    return {
      CallExpression(node) {
        const { callee } = node;
        const name =
          callee.type === "Identifier"
            ? calledName(context.sourceCode, callee)
            : callee.type === "MemberExpression"
              ? memberName(callee)
              : undefined;
        if (name && effectHooks.has(name)) {
          context.report({ node, messageId: "effect" });
        }
      },
    };
  },
});
