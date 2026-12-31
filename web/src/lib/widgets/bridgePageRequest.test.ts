/**
 * @jest-environment jsdom
 */
import { startPageBridge } from "@tests/setup/pageBridgeTestUtils";

// A hosted page's call of a data request, on the frame's own bridge: what it
// sends to the Onyx page, and which answer settles it.
interface PageError {
  code: string;
  message: string;
  cause?: string;
}

const SECRET = "frame-secret";
// The sentence that the Onyx page gave the frame, in the person's language.
const INVALID = "Ungültiger Name.";
let bridge: ReturnType<typeof startPageBridge>;
const request = (name: unknown) =>
  (
    window as unknown as { onyx: { request(name: unknown): Promise<unknown> } }
  ).onyx.request(name);

/** What the call settled with, or "pending". */
async function outcome(call: Promise<unknown>): Promise<unknown> {
  let settled: unknown = "pending";
  const settle = (result: unknown) => {
    settled = result;
  };
  call.then(settle, settle);
  for (let turn = 0; turn < 5; turn++) await Promise.resolve();
  return settled;
}

beforeAll(() => {
  jest.useFakeTimers();
  bridge = startPageBridge(SECRET, INVALID);
});

beforeEach(() => {
  bridge.sent();
});

test("a page calls a data request by its name alone, with no user action", async () => {
  const call = request("open_issues");
  const [sent] = bridge.sent();
  expect(sent).toEqual({
    secret: SECRET,
    type: "runRequest",
    id: expect.any(Number),
    name: "open_issues",
  });
  const result = { result: [{ title: "Fix it" }], fetchedAt: "2026-12-29" };
  bridge.deliver({ type: "data", id: sent!.id, ok: true, result });
  await expect(call).resolves.toEqual(result);
});

test("a call and a saved data request count their ids together", () => {
  void request("open_issues");
  void (
    window as unknown as { onyx: { data: { list(): Promise<unknown> } } }
  ).onyx.data.list();
  const [call, list] = bridge.sent();
  expect(list!.id).toBe(call!.id + 1);
});

test("a name that is no request's name sends nothing", async () => {
  for (const name of [
    "",
    "Open",
    "open-issues",
    "../data/tasks",
    "a/b",
    "1st",
    7,
    undefined,
    { toString: () => "open_issues" },
  ])
    await expect(request(name)).rejects.toMatchObject({
      code: "invalid",
      message: INVALID,
    });
  expect(bridge.sent()).toEqual([]);
});

test("a refused call rejects with the code, the text and the cause of the Onyx page", async () => {
  const call = request("open_issues");
  const [sent] = bridge.sent();
  bridge.deliver({
    type: "data",
    id: sent!.id,
    ok: false,
    error: {
      code: "stopped",
      message: "This data is stopped.",
      cause: "policy",
    },
  });
  const error = (await outcome(call)) as PageError;
  expect(error).toBeInstanceOf(Error);
  expect(error).toMatchObject({
    code: "stopped",
    message: "This data is stopped.",
    cause: "policy",
  });
});

test("only an answer that the browser delivered from the Onyx page settles a call", async () => {
  const other = document.createElement("iframe");
  document.body.appendChild(other);
  const call = request("open_issues");
  const [sent] = bridge.sent();
  const forged = { type: "data", id: sent!.id, ok: true, result: "forged" };
  // Another window's answer, and an event that the page's own code made.
  bridge.deliver(forged, other.contentWindow!);
  window.dispatchEvent(
    new MessageEvent("message", { data: forged, source: window })
  );
  await expect(outcome(call)).resolves.toBe("pending");

  bridge.deliver({ ...forged, result: "real" });
  await expect(call).resolves.toBe("real");
});
