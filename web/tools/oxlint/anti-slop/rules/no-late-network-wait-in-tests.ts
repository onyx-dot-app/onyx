import { defineRule, type ESTree } from "@oxlint/plugins";

import { callPath } from "../shared/test-syntax.ts";

const waits = new Set(["waitForRequest", "waitForResponse"]);
const chained = new Set(["then", "catch", "finally"]);

/** The call that an awaited expression starts, past `?.` and promise chains. */
function startedCall(node: ESTree.Node): ESTree.Node {
  const expression = node.type === "ChainExpression" ? node.expression : node;
  if (
    expression.type === "CallExpression" &&
    expression.callee.type === "MemberExpression" &&
    chained.has(callPath(expression.callee).at(-1) ?? "")
  ) {
    return startedCall(expression.callee.object);
  }
  return expression;
}

export const noLateNetworkWaitInTestsRule = defineRule({
  meta: {
    type: "problem",
    docs: {
      description:
        "Require a request or response wait to start before the action that causes it.",
    },
    messages: {
      late: "Start the wait before the action: `const response = page.waitForResponse(...)`, then the action, then `await response`. A wait started after the action can miss a fast response.",
    },
  },
  createOnce(context) {
    return {
      AwaitExpression(node) {
        const call = startedCall(node.argument);
        if (
          call.type === "CallExpression" &&
          waits.has(callPath(call.callee).at(-1) ?? "")
        ) {
          context.report({ node: call, messageId: "late" });
        }
      },
    };
  },
});
