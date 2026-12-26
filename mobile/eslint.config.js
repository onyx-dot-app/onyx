// https://docs.expo.dev/guides/using-eslint/
const { defineConfig } = require("eslint/config");
const expoConfig = require("eslint-config-expo/flat");
const eslintConfigPrettier = require("eslint-config-prettier");
const { spacing } = require("@onyx-ai/shared/nativewind-theme");

const SPACING_KEYS = Object.keys(spacing);

const DARK_VARIANT = "/(^|\\s)([\\w-]+:)*dark:/";
const BUILTIN_COLOR =
  "/(^|\\s)([\\w-]+:)*!?-?(bg|text|border|ring|fill|stroke|from|via|to|shadow)-((slate|gray|zinc|neutral|stone|red|orange|amber|yellow|lime|green|emerald|teal|cyan|sky|blue|indigo|violet|purple|fuchsia|pink|rose)-(50|[1-9]00|950)|black|white)(\\/\\S+)?!?(\\s|$)/";
const OFF_SCALE_SPACING = `/(^|\\s)([\\w-]+:)*!?-?(p|px|py|pt|pb|pl|pr|ps|pe|m|mx|my|mt|mb|ml|mr|ms|me|gap|gap-x|gap-y|space-x|space-y|w|h|size|min-w|min-h|max-w|max-h|top|bottom|left|right|start|end|inset|inset-x|inset-y|translate-x|translate-y)-(?!(${SPACING_KEYS.join("|")})!?(\\s|$)|\\d+\\/\\d+!?(\\s|$))\\d/`;
const DARK_MESSAGE =
  "Onyx color classes resolve per theme through `vars()`. Do not add a `dark:` variant.";
const COLOR_MESSAGE =
  "Use an Onyx color class (`bg-background-*`, `text-text-*`, `border-border-*`), not a built-in Tailwind color.";
const SPACING_MESSAGE = `Mobile spacing keys are pixels on the token scale (${SPACING_KEYS.join(", ")}). Translate a web step N to N x 4.`;
const themeBypassSelectors = [
  { selector: `Literal[value=${DARK_VARIANT}]`, message: DARK_MESSAGE },
  {
    selector: `TemplateElement[value.raw=${DARK_VARIANT}]`,
    message: DARK_MESSAGE,
  },
  { selector: `Literal[value=${BUILTIN_COLOR}]`, message: COLOR_MESSAGE },
  {
    selector: `TemplateElement[value.raw=${BUILTIN_COLOR}]`,
    message: COLOR_MESSAGE,
  },
  { selector: `Literal[value=${OFF_SCALE_SPACING}]`, message: SPACING_MESSAGE },
  {
    selector: `TemplateElement[value.raw=${OFF_SCALE_SPACING}]`,
    message: SPACING_MESSAGE,
  },
];

module.exports = defineConfig([
  expoConfig,
  // Must stay last to override conflicting rules.
  eslintConfigPrettier,
  {
    // eslint-config-expo's TS override sets a node-only import resolver, which
    // ignores package.json `exports`, so @onyx-ai/shared subpaths (e.g.
    // "/native") fail import/no-unresolved. Re-enable the exports-aware resolver.
    settings: {
      "import/resolver": { typescript: true, node: true },
    },
  },
  {
    files: ["src/**/*.{ts,tsx}"],
    ignores: ["src/components/ui/text.tsx"],
    rules: {
      "no-restricted-imports": [
        "error",
        {
          paths: [
            {
              name: "react-native",
              importNames: ["Text"],
              message: "Render text with `Text` from `@/components/ui/text`.",
            },
          ],
        },
      ],
    },
  },
  {
    files: ["src/**/*.{ts,tsx}"],
    rules: {
      "no-restricted-syntax": ["error", ...themeBypassSelectors],
    },
  },
  {
    ignores: ["dist/*", ".expo/*", "node_modules/*", "android/*", "ios/*"],
  },
]);
