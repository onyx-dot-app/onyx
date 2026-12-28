/**
 * Jest configuration with separate projects for different test environments.
 *
 * We use two separate projects:
 * 1. "unit" - *.test.ts, Node environment for pure unit tests (no DOM needed)
 * 2. "integration" - *.test.tsx, jsdom environment for React integration tests
 *
 * This allows us to run tests with the correct environment automatically
 * without needing @jest-environment comments in every test file.
 */

// Packages that ship as ESM and must be transformed to CommonJS for Jest.
// Add packages here when you encounter: "SyntaxError: Unexpected token 'export'".
// Entries are regex fragments matched against the package name.
const esmPackages = [
  "jose",
  "@jitl",
  "next-intl",
  "use-intl",
  "intl-messageformat",
  "@formatjs",
  "tslib",
  "@radix-ui",
  "@floating-ui",
  "msw",
  "until-async",
  "linguist-languages",
  "react-markdown",
  "remark-.*", // All remark packages
  "rehype-.*", // All rehype packages
  "unified",
  "shiki",
  "@shikijs",
  "oniguruma-.*",
  "regex",
  "regex-.*",
  "bail",
  "is-plain-obj",
  "trough",
  "vfile",
  "vfile-.*", // All vfile packages
  "unist-.*", // All unist packages
  "mdast-.*", // All mdast packages
  "hast-.*", // All hast packages
  "hastscript",
  "micromark.*", // All micromark packages
  "decode-named-character-reference",
  "character-entities.*", // All character-entities packages (incl. -html4, -legacy)
  "devlop",
  "comma-separated-tokens",
  "property-information",
  "space-separated-tokens",
  "html-void-elements",
  "html-url-attributes",
  "aria-attributes",
  "web-namespaces",
  "svg-tag-names",
  "style-to-object",
  "inline-style-parser",
  "ccount",
  "escape-string-regexp",
  "markdown-table",
  "longest-streak",
  "zwitch",
  "trim-lines",
  "stringify-entities",
  "estree-.*", // All estree packages
  "mime",
];

// Match the ESM packages in both bun layouts:
//   hoisted:  node_modules/<pkg>/...
//   isolated: node_modules/.bun/<pkg>@<version>/node_modules/<pkg>/...  (configVersion 1+)
// In the isolated layout the scope separator "/" is encoded as "+"
// (e.g. @radix-ui/react-dialog -> @radix-ui+react-dialog@1.1.17), so the
// package name is followed by "@", "+", or "/" depending on position.
const esmPackagesPattern =
  "/node_modules/(?!(\\.bun/)?(" + esmPackages.join("|") + ")[@/+])";

const sharedConfig = {
  setupFilesAfterEnv: ["<rootDir>/tests/setup/jest.setup.ts"],

  moduleNameMapper: {
    // Mock CSS files (before path alias resolution)
    // CSS/static assets cannot be executed in tests and must be mocked
    "^@/.*\\.(css|less|scss|sass)$": "<rootDir>/tests/setup/mocks/cssMock.js",
    "^katex/dist/katex.min.css$": "<rootDir>/tests/setup/mocks/cssMock.js",
    "\\.(css|less|scss|sass)$": "<rootDir>/tests/setup/mocks/cssMock.js",
    "\\.(jpg|jpeg|png|gif|svg|woff|woff2|ttf|eot)$":
      "<rootDir>/tests/setup/fileMock.js",
    "^@/providers/UserProvider$":
      "<rootDir>/tests/setup/mocks/components/UserProvider.tsx",
    // Path aliases (must come after specific mocks)
    "^@/(.*)$": "<rootDir>/src/$1",
    "^@tests/(.*)$": "<rootDir>/tests/$1",
    "^@opal$": "<rootDir>/lib/opal/src/index.ts",
    "^@opal/(.*)$": "<rootDir>/lib/opal/src/$1",
    "^@onyx-ai/dil/(.*)$": "<rootDir>/lib/dil/src/$1",
  },

  // lib/dil runs its own suite with a coverage floor: `bun run test:dil`.
  testPathIgnorePatterns: [
    "/node_modules/",
    "/tests/e2e/",
    "/.next/",
    "/lib/dil/",
  ],

  // Transform ES Modules in node_modules to CommonJS for Jest compatibility.
  // See `esmPackages` above to add packages.
  transformIgnorePatterns: [esmPackagesPattern],

  // Transpile-only (no type-checking; types are checked separately via `types:check`).
  transform: {
    // Opal's internal barrel self-imports (components importing sibling
    // primitives from their own public barrel) create circular requires.
    // SWC's default eager reexport codegen throws a TDZ error in that case,
    // so lazy-initialize these barrels inside lib/opal/. Keep app and test
    // files eager so the barrel graph loads at module-import time instead of
    // inside the first test's 5s timeout.
    "lib/opal/(?!.*\\.test\\.).+\\.(m?js|jsx|tsx?)$": [
      "@swc/jest",
      {
        jsc: {
          parser: {
            syntax: "typescript",
            tsx: true,
          },
          transform: {
            react: {
              runtime: "automatic",
            },
          },
          target: "es2022",
        },
        module: {
          type: "commonjs",
          lazy: ["@opal/components", "@opal/layouts", "@opal/core"],
        },
      },
    ],
    "^.+\\.(m?js|jsx|tsx?)$": [
      "@swc/jest",
      {
        jsc: {
          parser: {
            syntax: "typescript",
            tsx: true,
          },
          transform: {
            react: {
              runtime: "automatic",
            },
          },
          target: "es2022",
        },
        module: {
          type: "commonjs",
        },
      },
    ],
  },

  // Performance: Cache results between runs
  cache: true,
  cacheDirectory: "<rootDir>/.jest-cache",

  collectCoverageFrom: ["src/**/*.{ts,tsx}", "!src/**/*.d.ts"],

  coveragePathIgnorePatterns: ["/node_modules/", "/tests/", "/.next/"],

  clearMocks: true,
  resetMocks: false,
  restoreMocks: false,
};

// A fixed zone that is not UTC, so that tests of local time fail on a wrong
// conversion on every machine. Workers inherit it.
process.env.TZ = "America/Los_Angeles";

module.exports = {
  maxWorkers: "50%",
  projects: [
    {
      displayName: "unit",
      ...sharedConfig,
      testEnvironment: "node",
      testMatch: ["**/*.test.ts"],
    },
    {
      displayName: "integration",
      ...sharedConfig,
      testEnvironment: "jsdom",
      testMatch: ["**/*.test.tsx"],
    },
  ],
};
