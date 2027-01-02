const expoPreset = require("jest-expo/jest-preset");

// A fixed zone that is not UTC, so that tests of local time fail on a wrong conversion on every
// machine. Workers inherit it.
process.env.TZ = "America/Los_Angeles";

module.exports = {
  preset: "jest-expo",
  // Like Metro, resolve Babel helpers for shared modules outside the app root.
  modulePaths: ["<rootDir>/node_modules"],
  moduleNameMapper: {
    "^@/(.*)$": "<rootDir>/src/$1",
  },
  testMatch: ["<rootDir>/src/**/__tests__/**/*.test.ts?(x)"],
  setupFilesAfterEnv: ["<rootDir>/jest.setup.ts"],
  transformIgnorePatterns: [
    expoPreset.transformIgnorePatterns[0].replace(
      "standard-navigation",
      "standard-navigation|nativewind|react-native-css-interop|@rn-primitives|mdast-util-|micromark|unist-util-|devlop|decode-named-character-reference|character-entities|longest-streak|zwitch",
    ),
    ...expoPreset.transformIgnorePatterns.slice(1),
  ],
};
