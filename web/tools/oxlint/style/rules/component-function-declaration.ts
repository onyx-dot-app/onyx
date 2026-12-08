import { defineRule } from "@oxlint/plugins";
import type { ESTree, SourceCode } from "@oxlint/plugins";

import { unwrapExpression } from "../../shared/expressions.ts";
import { resolveVariable } from "../../shared/resolve-variable.ts";

const COMPONENT_NAME = /^[A-Z][A-Za-z0-9]*$/;

type FunctionNode =
  | ESTree.ArrowFunctionExpression
  | ESTree.FunctionExpression
  | ESTree.FunctionDeclaration;

function isReturnedMapCallback(
  node: FunctionNode,
  owner: FunctionNode
): boolean {
  const call = node.parent;
  if (
    call?.type !== "CallExpression" ||
    call.arguments[0] !== node ||
    call.callee.type !== "MemberExpression" ||
    call.callee.computed ||
    call.callee.property.type !== "Identifier" ||
    call.callee.property.name !== "map"
  ) {
    return false;
  }
  let expression: ESTree.Expression = call;
  for (let parent = expression.parent; parent; parent = expression.parent) {
    if (parent === owner) return parent.body === expression;
    if (parent.type === "ReturnStatement")
      return parent.argument === expression;
    if (
      (parent.type === "ConditionalExpression" && parent.test !== expression) ||
      (parent.type === "LogicalExpression" &&
        (parent.operator !== "&&" || parent.right === expression)) ||
      parent.type === "ParenthesizedExpression"
    ) {
      expression = parent;
    } else {
      return false;
    }
  }
  return false;
}

function isJsxValue(node: ESTree.Node | null | undefined): boolean {
  if (!node) return false;
  const value = unwrapExpression(node);
  switch (value.type) {
    case "JSXElement":
    case "JSXFragment":
      return true;
    case "ConditionalExpression":
      return isJsxValue(value.consequent) || isJsxValue(value.alternate);
    case "LogicalExpression":
      return (
        (value.operator !== "&&" && isJsxValue(value.left)) ||
        isJsxValue(value.right)
      );
    default:
      return false;
  }
}

function returnsJsx(node: FunctionNode): boolean {
  if (node.body.type !== "BlockStatement") return isJsxValue(node.body);
  const visit = (statement: ESTree.Node | null | undefined): boolean => {
    if (!statement) return false;
    switch (statement.type) {
      case "ReturnStatement":
        return isJsxValue(statement.argument);
      case "BlockStatement":
        return statement.body.some(visit);
      case "IfStatement":
        return visit(statement.consequent) || visit(statement.alternate);
      case "SwitchStatement":
        return statement.cases.some((branch) => branch.consequent.some(visit));
      case "TryStatement":
        return (
          visit(statement.block) ||
          visit(statement.handler?.body) ||
          visit(statement.finalizer)
        );
      default:
        return false;
    }
  };
  return node.body.body.some(visit);
}

const REACT_WRAPPERS = new Set(["memo", "forwardRef"]);

function isReactWrapper(
  callee: ESTree.CallExpression["callee"],
  sourceCode: SourceCode
): boolean {
  const reference = callee.type === "MemberExpression" ? callee.object : callee;
  if (reference.type !== "Identifier") return false;
  const [definition] = resolveVariable(sourceCode, reference)?.defs ?? [];
  if (
    definition?.type !== "ImportBinding" ||
    definition.parent.type !== "ImportDeclaration" ||
    definition.parent.source.value !== "react"
  ) {
    return false;
  }
  if (
    callee.type === "Identifier" &&
    definition.node.type === "ImportSpecifier"
  ) {
    const imported = definition.node.imported;
    return REACT_WRAPPERS.has(
      imported.type === "Identifier" ? imported.name : imported.value
    );
  }
  if (
    callee.type !== "MemberExpression" ||
    (definition.node.type !== "ImportDefaultSpecifier" &&
      definition.node.type !== "ImportNamespaceSpecifier")
  ) {
    return false;
  }
  const property = callee.property;
  return callee.computed
    ? property.type === "Literal" &&
        typeof property.value === "string" &&
        REACT_WRAPPERS.has(property.value)
    : property.type === "Identifier" && REACT_WRAPPERS.has(property.name);
}

export const componentFunctionDeclarationRule = defineRule({
  meta: {
    type: "suggestion",
    docs: {
      description: "Write components as `function` declarations.",
    },
    messages: {
      arrowComponent:
        "Write `{{name}}` as a function declaration. If a React wrapper takes the function inline, give it a name.",
    },
  },
  createOnce(context) {
    const stack: { name: string | null; node: FunctionNode; jsx: boolean }[] =
      [];
    const enter = (node: FunctionNode): void => {
      let child: ESTree.Node = node;
      let parent = node.parent;
      while (
        parent?.type === "CallExpression" &&
        parent.arguments[0] === child &&
        isReactWrapper(parent.callee, context.sourceCode)
      ) {
        child = parent;
        parent = parent.parent;
      }
      if (child !== node && node.type === "FunctionExpression" && node.id) {
        parent = null;
      }
      const name =
        node.type !== "FunctionDeclaration" &&
        parent?.type === "VariableDeclarator" &&
        parent.id.type === "Identifier" &&
        COMPONENT_NAME.test(parent.id.name)
          ? parent.id.name
          : null;
      stack.push({ name, node, jsx: false });
    };
    const exit = (): void => {
      const frame = stack.pop();
      if (!frame?.jsx) return;
      const owner = stack[stack.length - 1];
      if (
        owner &&
        returnsJsx(frame.node) &&
        isReturnedMapCallback(frame.node, owner.node)
      ) {
        owner.jsx = true;
      }
      if (frame.name) {
        context.report({
          node: frame.node,
          messageId: "arrowComponent",
          data: { name: frame.name },
        });
      }
    };
    const markJsx = (): void => {
      const top = stack[stack.length - 1];
      if (top) top.jsx = true;
    };
    return {
      ArrowFunctionExpression: enter,
      "ArrowFunctionExpression:exit": exit,
      FunctionExpression: enter,
      "FunctionExpression:exit": exit,
      FunctionDeclaration: enter,
      "FunctionDeclaration:exit": exit,
      JSXElement: markJsx,
      JSXFragment: markJsx,
    };
  },
});
