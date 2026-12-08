import { defineRule } from "@oxlint/plugins";
import type { ESTree } from "@oxlint/plugins";

const CALLABLE_INTL_FORMATTERS = new Set([
  "Collator",
  "DateTimeFormat",
  "NumberFormat",
]);

const INTL_FORMATTERS = new Set([
  ...CALLABLE_INTL_FORMATTERS,
  "DisplayNames",
  "DurationFormat",
  "ListFormat",
  "PluralRules",
  "RelativeTimeFormat",
  "Segmenter",
]);

const FORMAT_METHODS = new Set([
  "toLocaleString",
  "toLocaleDateString",
  "toLocaleTimeString",
]);

function isLocaleLiteral(
  node: ESTree.Node | null | undefined
): node is ESTree.Node {
  if (node?.type === "Literal") return typeof node.value === "string";
  if (node?.type === "ArrayExpression") {
    return node.elements.some(isLocaleLiteral);
  }
  return false;
}

export const noHardcodedLocaleRule = defineRule({
  meta: {
    type: "problem",
    docs: {
      description:
        "Disallow hard-coded formatting locales; use `useFormatter` and `useLocale`.",
    },
    messages: {
      hardcodedLocale:
        "A literal locale ignores the user's locale. Format dates and numbers with `useFormatter` or `useLocale` from next-intl.",
    },
  },
  createOnce(context) {
    const checkLocale = (
      node: ESTree.CallExpression | ESTree.NewExpression
    ) => {
      const callee = node.callee;
      const locale = node.arguments[0];
      if (callee.type !== "MemberExpression" || !isLocaleLiteral(locale))
        return;
      const method = callee.computed
        ? callee.property.type === "Literal" && callee.property.value
        : callee.property.type === "Identifier" && callee.property.name;
      const intl =
        callee.object.type === "Identifier" && callee.object.name === "Intl";
      const intlFormatter =
        intl &&
        typeof method === "string" &&
        (node.type === "NewExpression"
          ? INTL_FORMATTERS.has(method)
          : CALLABLE_INTL_FORMATTERS.has(method));
      if (
        intlFormatter ||
        (node.type === "CallExpression" &&
          typeof method === "string" &&
          FORMAT_METHODS.has(method))
      ) {
        context.report({ node: locale, messageId: "hardcodedLocale" });
      }
    };
    return { CallExpression: checkLocale, NewExpression: checkLocale };
  },
});
