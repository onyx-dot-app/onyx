// Run by src/lib/jestSetup.test.ts, which expects this test to fail.
it("catches the error of an unmocked fetch", async () => {
  await expect(fetch("http://guard.test/node")).rejects.toThrow(TypeError);
});
