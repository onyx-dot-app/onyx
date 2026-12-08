import { defineRule } from "@oxlint/plugins";
import type { ESTree, SourceCode } from "@oxlint/plugins";

import { unwrapExpression } from "../../shared/expressions.ts";
import { resolveConstantInitializer } from "../../shared/resolve-variable.ts";

import { classNameAttribute } from "../shared/class-names.ts";

function hasInterpolatedTemplate(
  wrapped: ESTree.Expression,
  sourceCode: SourceCode,
  visited = new Set<ESTree.Expression>()
): boolean {
  const expression = unwrapExpression(wrapped);
  switch (expression.type) {
    case "TemplateLiteral":
      return expression.expressions.length > 0;
    case "ConditionalExpression":
      return (
        hasInterpolatedTemplate(expression.consequent, sourceCode, visited) ||
        hasInterpolatedTemplate(expression.alternate, sourceCode, visited)
      );
    case "LogicalExpression":
      return (
        (expression.operator !== "&&" &&
          hasInterpolatedTemplate(expression.left, sourceCode, visited)) ||
        hasInterpolatedTemplate(expression.right, sourceCode, visited)
      );
    case "Identifier": {
      const initializer = resolveConstantInitializer(sourceCode, expression);
      if (!initializer || visited.has(initializer)) return false;
      visited.add(initializer);
      return hasInterpolatedTemplate(initializer, sourceCode, visited);
    }
    default:
      return false;
  }
}

export const noTemplateClassNameRule = defineRule({
  meta: {
    type: "suggestion",
    docs: {
      description: "Disallow template literals in className; use `cn`.",
    },
    messages: {
      templateClassName:
        "Build class names with `cn` from `@opal/utils`, not a template literal. `cn` merges conflicting Tailwind classes.",
    },
  },
  createOnce(context) {
    return {
      JSXOpeningElement(node) {
        const attribute = classNameAttribute(node);
        const value = attribute?.value;
        if (
          attribute &&
          value?.type === "JSXExpressionContainer" &&
          value.expression.type !== "JSXEmptyExpression" &&
          hasInterpolatedTemplate(value.expression, context.sourceCode)
        ) {
          context.report({ node: attribute, messageId: "templateClassName" });
        }
      },
    };
  },
});
