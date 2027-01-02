import type { ESTree, Scope, SourceCode, Variable } from "@oxlint/plugins";

export function resolveVariable(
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

export function resolveConstantInitializer(
  sourceCode: SourceCode,
  identifier: ESTree.IdentifierReference
): ESTree.Expression | null {
  const definitions = resolveVariable(sourceCode, identifier)?.defs;
  const definition = definitions?.[0];
  if (
    definitions?.length !== 1 ||
    definition?.type !== "Variable" ||
    definition.node.type !== "VariableDeclarator" ||
    definition.node.parent.kind !== "const" ||
    definition.node.id.type !== "Identifier"
  ) {
    return null;
  }
  return definition.node.init;
}
