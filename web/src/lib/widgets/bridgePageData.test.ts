/**
 * @jest-environment jsdom
 */
import { PAGE_DATA_VALUE_MAX_CHARACTERS } from "@onyx-ai/shared/widgets";
import { startPageBridge } from "@tests/setup/pageBridgeTestUtils";

interface PageData {
  list(): Promise<unknown>;
  get(name: unknown): Promise<unknown>;
  set(name: unknown, value: unknown, revision?: unknown): Promise<unknown>;
  delete(name: unknown, revision?: unknown): Promise<unknown>;
}

const SECRET = "frame-secret";
const NO_ACTION = { code: "no_user_action" };
let bridge: ReturnType<typeof startPageBridge>;
const data = () =>
  (window as unknown as { onyx: { data: PageData } }).onyx.data;

/** An answer of the Onyx page to the request `id`. */
function answer(id: number, outcome: object, source?: Window) {
  bridge.deliver({ type: "data", id, ...outcome }, source);
}

/** What the request settled with, or "pending". */
async function outcome(request: Promise<unknown>): Promise<unknown> {
  let settled: unknown = "pending";
  const settle = (result: unknown) => {
    settled = result;
  };
  request.then(settle, settle);
  for (let turn = 0; turn < 5; turn++) await Promise.resolve();
  return settled;
}

/** A write on a new user action, and the request that the bridge sent. */
function write(value: unknown, revision?: number) {
  bridge.press();
  const request = data().set("tasks", value, revision);
  const [sent] = bridge.sent();
  if (!sent) throw new Error("The bridge sent no write");
  return { request, id: sent.id, sent };
}

beforeAll(() => {
  // The bridge keeps the clock that it finds, so the tests' clock comes first.
  jest.useFakeTimers();
  bridge = startPageBridge(SECRET);
});

beforeEach(() => {
  bridge.sent();
});

test("a page reads with no user action, and each answer settles its own request", async () => {
  const value = data().get("tasks");
  const names = data().list();
  const [first, second] = bridge.sent();
  expect(first).toEqual({
    secret: SECRET,
    type: "getData",
    id: expect.any(Number),
    name: "tasks",
  });
  expect(second).toEqual({
    secret: SECRET,
    type: "listData",
    id: expect.any(Number),
  });
  expect(second!.id).not.toBe(first!.id);

  // The later request gets its answer first.
  answer(second!.id, { ok: true, result: [] });
  await expect(outcome(names)).resolves.toEqual([]);
  await expect(outcome(value)).resolves.toBe("pending");
  const found = { value: ["a"], revision: 3, updatedAt: "2026-12-29" };
  answer(first!.id, { ok: true, result: found });
  await expect(value).resolves.toEqual(found);
});

test("only the Onyx page's answer settles a request, and only once", async () => {
  const other = document.createElement("iframe");
  document.body.appendChild(other);
  const value = data().get("tasks");
  const [request] = bridge.sent();
  answer(
    request!.id,
    { ok: true, result: "another window's" },
    other.contentWindow!
  );
  await expect(outcome(value)).resolves.toBe("pending");
  answer(request!.id + 1, { ok: true, result: "another request's" });
  await expect(outcome(value)).resolves.toBe("pending");

  answer(request!.id, { ok: true, result: null });
  answer(request!.id, { ok: true, result: "a second answer" });
  await expect(value).resolves.toBeNull();
});

test("a write needs a user action: an event that a script makes does not count", async () => {
  window.dispatchEvent(new MouseEvent("pointerdown"));
  window.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter" }));
  for (const refused of [
    data().set("tasks", ["a"], null),
    data().delete("tasks", 1),
  ]) {
    await expect(refused).rejects.toMatchObject(NO_ACTION);
  }
  expect(bridge.sent()).toEqual([]);
});

test("one user action allows one write", async () => {
  const { request, id, sent } = write(["a"]);
  expect(sent).toEqual({
    secret: SECRET,
    type: "setData",
    id: expect.any(Number),
    name: "tasks",
    json: '["a"]',
    revision: null,
  });
  // The same action allows no second write while the first one runs.
  await expect(data().delete("tasks", 1)).rejects.toMatchObject(NO_ACTION);

  const saved = { revision: 1, updatedAt: "2026-12-29" };
  answer(id, { ok: true, result: saved });
  await expect(request).resolves.toEqual(saved);
  // Nor after it landed.
  await expect(data().set("tasks", ["b"], 1)).rejects.toMatchObject(NO_ACTION);
  expect(bridge.sent()).toEqual([]);

  bridge.press();
  void data().delete("tasks", 1);
  expect(bridge.sent()).toEqual([
    {
      secret: SECRET,
      type: "deleteData",
      id: expect.any(Number),
      name: "tasks",
      revision: 1,
    },
  ]);
});

test("a user action allows a write for five seconds", async () => {
  bridge.press();
  jest.advanceTimersByTime(5001);
  await expect(data().set("tasks", ["late"])).rejects.toMatchObject(NO_ACTION);
  expect(bridge.sent()).toEqual([]);

  bridge.press();
  jest.advanceTimersByTime(5000);
  void data().set("tasks", ["in time"]);
  expect(bridge.sent()).toHaveLength(1);
});

test("a press allows a write after a read that took longer than a second", async () => {
  bridge.press();
  const read = data().get("tasks");
  const [sent] = bridge.sent();
  // Longer than the second that a prompt in an Onyx app has.
  jest.advanceTimersByTime(3000);
  answer(sent!.id, { ok: true, result: { value: ["a"], revision: 1 } });
  await expect(read).resolves.toEqual({ value: ["a"], revision: 1 });
  void data().set("tasks", ["a", "b"], 1);
  expect(bridge.sent()).toMatchObject([{ type: "setData", revision: 1 }]);
});

test("a refused stale write gives the current value, and five more seconds to write again", async () => {
  const stale = write(["b"], 1);
  jest.advanceTimersByTime(4500);
  const current = { value: ["a", "c"], revision: 2, updatedAt: "2026-12-29" };
  const conflict = {
    ok: false,
    error: { code: "conflict", message: '"tasks" changed.', current },
  };
  answer(stale.id, conflict);
  const refusal = await outcome(stale.request);
  expect(refusal).toBeInstanceOf(Error);
  expect(refusal).toMatchObject({
    code: "conflict",
    message: '"tasks" changed.',
    current,
  });

  // More than five seconds after the click, on the same action.
  jest.advanceTimersByTime(4500);
  const again = data().set("tasks", ["a", "c", "b"], 2);
  const [retry] = bridge.sent();
  expect(retry).toMatchObject({ type: "setData", revision: 2 });
  // The action that came back is gone five seconds after the refusal.
  answer(retry!.id, conflict);
  await expect(outcome(again)).resolves.toMatchObject({ code: "conflict" });
  jest.advanceTimersByTime(5001);
  await expect(data().set("tasks", [], 2)).rejects.toMatchObject(NO_ACTION);
  expect(bridge.sent()).toEqual([]);
});

test("only a stale write gives its user action back", async () => {
  for (const code of [
    "no_user_action",
    "too_many",
    "read_only",
    "too_large",
    "invalid",
    "unavailable",
  ]) {
    const refused = write(["a"]);
    answer(refused.id, { ok: false, error: { code, message: "Refused." } });
    await expect(refused.request).rejects.toMatchObject({ code });
    await expect(data().set("tasks", ["a"])).rejects.toMatchObject(NO_ACTION);
  }
  expect(bridge.sent()).toEqual([]);
});

describe("an answer that the page's own code makes", () => {
  const REFUSAL = {
    ok: false,
    error: { code: "conflict", message: "Forged." },
  };

  /** A write that is still open, which no forged answer may settle, and
   * whose user action no forged answer may give back. */
  async function expectStillOpen(request: Promise<unknown>) {
    await expect(outcome(request)).resolves.toBe("pending");
    await expect(data().set("tasks", ["again"])).rejects.toMatchObject(
      NO_ACTION
    );
    expect(bridge.sent()).toEqual([]);
  }

  test("an event that a script dispatches, with the Onyx page as its source", async () => {
    const { request, id } = write(["a"]);
    window.dispatchEvent(
      new MessageEvent("message", {
        source: window.parent.parent,
        data: { type: "data", id, ...REFUSAL },
      })
    );
    await expectStillOpen(request);
  });

  test("a message from another window, with a source getter that names the Onyx page", async () => {
    const other = document.createElement("iframe");
    document.body.appendChild(other);
    const { request, id } = write(["a"]);
    const source = jest
      .spyOn(MessageEvent.prototype, "source", "get")
      .mockReturnValue(window);
    try {
      // As a message that the page posts to its own window: the browser
      // makes the event, and its real source is not the Onyx page.
      answer(id, REFUSAL, other.contentWindow!);
    } finally {
      source.mockRestore();
    }
    await expectStillOpen(request);
  });

  test("a data getter that turns the Onyx page's answer into a refusal", async () => {
    const { request, id } = write(["a"]);
    const forged = jest
      .spyOn(MessageEvent.prototype, "data", "get")
      .mockReturnValue({ type: "data", id, ...REFUSAL });
    try {
      answer(id, { ok: true, result: { revision: 1 } });
    } finally {
      forged.mockRestore();
    }
    await expect(request).resolves.toEqual({ revision: 1 });
    await expect(data().set("tasks", ["again"])).rejects.toMatchObject(
      NO_ACTION
    );
  });

  test("a Function.prototype.call that answers for the event's getters", async () => {
    const other = document.createElement("iframe");
    document.body.appendChild(other);
    const { request, id } = write(["a"]);
    const [source, data] = (["source", "data"] as const).map(
      (name) =>
        Object.getOwnPropertyDescriptor(MessageEvent.prototype, name)!.get!
    );
    // The `call` that the getters inherit. In a browser that is the page's
    // own, which its code can replace. Here the getters are of another realm.
    const inherited: Pick<Function, "call"> = Object.getPrototypeOf(source);
    const call = inherited.call;
    const forged = new Map<unknown, unknown>([
      [source, window],
      [data, { type: "data", id, ...REFUSAL }],
    ]);
    inherited.call = function (
      this: Function,
      ...rest: Parameters<Function["call"]>
    ) {
      return forged.has(this) ? forged.get(this) : call.apply(this, rest);
    };
    try {
      answer(id, { ok: true, result: null }, other.contentWindow!);
    } finally {
      inherited.call = call;
    }
    await expectStillOpen(request);
  });
});

test("refuses what cannot be saved before it sends it or takes the user action", async () => {
  bridge.press();
  const cycle: unknown[] = [];
  cycle.push(cycle);
  for (const refused of [
    data().get(""),
    data().get(".."),
    data().get("a/b"),
    data().get(5),
    data().set("-tasks", 1),
    data().set("tasks", undefined),
    data().set("tasks", cycle),
    data().set("tasks", BigInt(1)),
    data().set("tasks", 1, "3"),
    data().set("tasks", 1, -1),
    data().delete("tasks"),
    data().delete("a b", 1),
  ]) {
    await expect(refused).rejects.toMatchObject({ code: "invalid" });
  }
  await expect(
    data().set("tasks", "x".repeat(PAGE_DATA_VALUE_MAX_CHARACTERS))
  ).rejects.toMatchObject({ code: "too_large" });
  expect(bridge.sent()).toEqual([]);

  void data().set("tasks", 1);
  expect(bridge.sent()).toHaveLength(1);
});

test("the page's code cannot read the secret through a setter", () => {
  const seen: unknown[] = [];
  Object.defineProperty(Object.prototype, "secret", {
    configurable: true,
    set(value) {
      seen.push(value);
    },
  });
  try {
    bridge.press();
    void data().list();
    void data().get("tasks");
    void data().set("tasks", 1);
  } finally {
    delete (Object.prototype as { secret?: unknown }).secret;
  }
  expect(bridge.sent()).toHaveLength(3);
  expect(seen).toEqual([]);
});
