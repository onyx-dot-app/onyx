import { defineRule } from "@oxlint/plugins";

import { callPath } from "../shared/test-syntax.ts";

const waits = new Set(["waitForRequest", "waitForResponse"]);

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
        const call = node.argument;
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
