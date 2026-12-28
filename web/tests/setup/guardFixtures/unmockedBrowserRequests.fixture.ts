/**
 * @jest-environment jsdom
 */
// Run by src/lib/jestSetup.test.ts, which expects both tests to fail.
it("catches the error of an unmocked fetch", async () => {
  await expect(
    fetch(new Request("http://guard.test/jsdom", { method: "POST" }))
  ).rejects.toThrow(TypeError);
});

it("catches the error of an unmocked XMLHttpRequest", () => {
  const request = new XMLHttpRequest();
  request.open("PUT", "http://guard.test/xhr");
  expect(() => request.send()).toThrow(TypeError);
});
