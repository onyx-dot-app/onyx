import type { ESTree, SourceCode } from "@oxlint/plugins";

import { unwrapExpression } from "../../shared/expressions.ts";
import { resolveConstantInitializer } from "../../shared/resolve-variable.ts";

const CLASS_FUNCTIONS = new Set(["cn", "clsx", "cx", "classNames", "twMerge"]);

/**
 * Static class names in a `className` value: string literals, template literal
 * text and the string parts of `cn(...)` / `clsx(...)` calls, conditionals,
 * logical expressions, arrays and object keys. Tokens keep their variant
 * prefixes; use `baseClass` to strip them.
 */
export function staticClassNames(
  value: ESTree.JSXAttribute["value"],
  sourceCode?: SourceCode
): string[] {
  const strings: string[] = [];
  const visited = new Set<ESTree.Expression>();
  const visit = (wrapped: ESTree.Node | null | undefined): void => {
    if (!wrapped) return;
    const node = unwrapExpression(wrapped);
    switch (node.type) {
      case "Identifier": {
        if (!sourceCode) return;
        const initializer = resolveConstantInitializer(sourceCode, node);
        if (!initializer || visited.has(initializer)) return;
        visited.add(initializer);
        visit(initializer);
        return;
      }
      case "Literal":
        if (typeof node.value === "string") strings.push(node.value);
        return;
      case "TemplateLiteral":
        node.quasis.forEach((quasi) => strings.push(quasi.value.raw));
        node.expressions.forEach(visit);
        return;
      case "JSXExpressionContainer":
        visit(node.expression);
        return;
      case "CallExpression":
        if (
          node.callee.type === "Identifier" &&
          CLASS_FUNCTIONS.has(node.callee.name)
        ) {
          node.arguments.forEach(visit);
        }
        return;
      case "ConditionalExpression":
        visit(node.consequent);
        visit(node.alternate);
        return;
      case "LogicalExpression":
        if (node.operator !== "&&") visit(node.left);
        visit(node.right);
        return;
      case "ArrayExpression":
        node.elements.forEach(visit);
        return;
      case "ObjectExpression":
        node.properties.forEach((property) => {
          if (property.type !== "Property") return;
          if (property.key.type === "Identifier" && !property.computed) {
            strings.push(property.key.name);
          } else {
            visit(property.key);
          }
        });
        return;
      default:
        return;
    }
  };
  visit(value);
  return strings.flatMap((text) => text.split(/\s+/)).filter(Boolean);
}

/** A class name without its variant prefixes (`md:`, `hover:`) and `!` marker. */
export function baseClass(token: string): string {
  return (token.split(":").pop() ?? "").replace(/^!|!$/g, "");
}

/** The `className` attribute of a JSX element, if it has one. */
export function classNameAttribute(
  node: ESTree.JSXOpeningElement
): ESTree.JSXAttribute | null {
  for (const attribute of node.attributes) {
    if (
      attribute.type === "JSXAttribute" &&
      attribute.name.type === "JSXIdentifier" &&
      attribute.name.name === "className"
    ) {
      return attribute;
    }
  }
  return null;
}
