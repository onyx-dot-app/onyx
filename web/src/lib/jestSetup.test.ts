import { spawnSync } from "child_process";
import path from "path";

// Pins how the shared Jest setup (tests/setup/jest.setup.ts) guards tests.
describe("console spies", () => {
  // The two tests run in order.
  it("installs a console.error spy and does not restore it", () => {
    jest.spyOn(console, "error").mockImplementation(() => undefined);
    expect(jest.isMockFunction(console.error)).toBe(true);
  });

  it("starts the next test with the guarded console.error", () => {
    expect(jest.isMockFunction(console.error)).toBe(false);
  });
});

describe("unmocked requests", () => {
  it("fail the test even when the test catches the request error", () => {
    const webRoot = path.resolve(__dirname, "../..");
    const { projects } = require("../../jest.config.js") as {
      projects: { displayName: string }[];
    };
    const unit = projects.find((project) => project.displayName === "unit");
    const config = {
      ...unit,
      rootDir: webRoot,
      testMatch: ["<rootDir>/tests/setup/guardFixtures/*.fixture.ts"],
    };

    const run = spawnSync(
      process.execPath,
      [
        require.resolve("jest/bin/jest"),
        "--ci",
        "--runInBand",
        "--config",
        JSON.stringify(config),
      ],
      { cwd: webRoot, encoding: "utf8" }
    );

    expect(run.stderr).toContain("Tests:       3 failed, 3 total");
    expect(run.stderr).toContain(
      "unmocked request: GET http://guard.test/node"
    );
    expect(run.stderr).toContain(
      "unmocked request: POST http://guard.test/jsdom"
    );
    expect(run.stderr).toContain("unmocked request: PUT http://guard.test/xhr");
    expect(run.status).toBe(1);
  });
});
