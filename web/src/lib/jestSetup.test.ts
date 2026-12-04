// Pins how the shared Jest setup (tests/setup/jest.setup.ts) guards the
// console between tests. The two tests run in order.
describe("console spies", () => {
  it("installs a console.error spy and does not restore it", () => {
    jest.spyOn(console, "error").mockImplementation(() => undefined);
    expect(jest.isMockFunction(console.error)).toBe(true);
  });

  it("starts the next test with the guarded console.error", () => {
    expect(jest.isMockFunction(console.error)).toBe(false);
  });
});
