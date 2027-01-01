/**
 * The DIL package runs its own Jest suite so that it can hold a coverage floor.
 * `bun run test:dil` in web/ runs it with coverage, and CI fails when a file
 * drops below the thresholds. Raise them after you add tests.
 */
const swc = [
  "@swc/jest",
  {
    jsc: { parser: { syntax: "typescript" }, target: "es2022" },
    module: { type: "commonjs" },
  },
];

module.exports = {
  rootDir: __dirname,
  roots: ["<rootDir>/src"],
  testEnvironment: "node",
  testMatch: ["**/*.test.ts"],
  setupFiles: ["<rootDir>/jest.setup.cjs"],
  moduleNameMapper: { "^@onyx-ai/dil/(.*)$": "<rootDir>/src/$1" },
  transform: { "^.+\\.(m?js|ts)$": swc },
  // QuickJS ships its browser build as ESM. Bun keeps packages under .bun/.
  transformIgnorePatterns: ["/node_modules/(?!(\\.bun/)?@jitl[@/+])"],
  cacheDirectory: "<rootDir>/../../.jest-cache/dil",
  // createComputeWorker needs import.meta.url, which only the bundler gives.
  // Tests replace it with a fake worker.
  collectCoverageFrom: [
    "src/**/*.ts",
    "!src/**/*.test.ts",
    "!src/createComputeWorker.ts",
  ],
  coverageReporters: ["text-summary", "text"],
  coverageThreshold: {
    global: { statements: 95, branches: 90, functions: 95, lines: 95 },
    // Jest resolves threshold globs from the working directory, not rootDir.
    [`${__dirname}/src/**/*.ts`]: {
      statements: 90,
      branches: 80,
      functions: 90,
      lines: 90,
    },
  },
  clearMocks: true,
};
