import { defineRule } from "@oxlint/plugins";

import {
  baseClass,
  classNameAttribute,
  staticClassNames,
} from "../shared/class-names.ts";

const PALETTE =
  "slate|gray|zinc|neutral|stone|red|orange|amber|yellow|lime|green|emerald|teal|cyan|sky|blue|indigo|violet|purple|fuchsia|pink|rose";
const COLOR_UTILITY =
  "bg|text|border(?:-[xytrblse])?|ring|ring-offset|outline|divide|fill|stroke|from|via|to|decoration|accent|caret|placeholder|shadow";
const BUILTIN_COLOR = new RegExp(
  `^-?(?:${COLOR_UTILITY})-(?:(?:${PALETTE})-(?:50|[1-9]00|950)|black|white)(?:/\\S+)?$`
);

export const noThemeBypassClassesRule = defineRule({
  meta: {
    type: "problem",
    docs: {
      description:
        "Disallow `dark:` variants and built-in Tailwind colors; use Opal token classes.",
    },
    messages: {
      darkVariant:
        "`{{className}}`: the Opal tokens already define both themes, and a `dark:` override breaks dark mode. Use a token class.",
      builtinColor:
        "`{{className}}` is a built-in Tailwind color. Use a token class (`text-0X`, `background-neutral-0X`, `background-tint-0X`, `border-0X`, `action-*`, `status-*`, `theme-*`) from `web/lib/shared/tokens/`.",
    },
  },
  createOnce(context) {
    return {
      JSXOpeningElement(node) {
        const attribute = classNameAttribute(node);
        if (attribute === null) return;
        for (const className of staticClassNames(
          attribute.value,
          context.sourceCode
        )) {
          const messageId = className.split(":").slice(0, -1).includes("dark")
            ? "darkVariant"
            : BUILTIN_COLOR.test(baseClass(className))
              ? "builtinColor"
              : null;
          if (messageId === null) continue;
          context.report({ node: attribute, messageId, data: { className } });
        }
      },
    };
  },
});
