import type { ComputeRequest } from "./computeClient";

type Handler = (event: { data: ComputeRequest }) => Promise<void>;
const posted: unknown[] = [];
const worker = globalThis as unknown as {
  onmessage?: Handler;
  postMessage: (value: unknown) => void;
};

beforeAll(async () => {
  Object.assign(globalThis, { self: globalThis });
  worker.postMessage = (value) => posted.push(value);
  await import("./compute.worker");
});
beforeEach(() => {
  posted.length = 0;
});

const source = `<card title="Sales">
<slider id="rate" min={1} max={100} value={10}/>
<compute>return {total: inputs.rate * 1000}</compute>
<metric label="Total" value={result.total}/>
<chart labels={["A","B","C"]} unit="usd"><series name="R" data={[72,96,131]}/></chart>
</card>`;
const question = "Revenue was $72k, $96k and $131k";
const send = (state: Map<string, number>, text = source) =>
  requireHandler()({ data: { source: text, state, question } });
function requireHandler() {
  if (!worker.onmessage) throw Error("The worker did not start");
  return worker.onmessage;
}
const reply = () => posted.at(-1) as { suspect: boolean } | null;

test("runs a card in the sandbox and keeps the first suspect verdict for later inputs", async () => {
  await send(new Map());
  expect(reply()?.suspect).toBe(true);
  await send(new Map([["rate", 50]]));
  expect(reply()?.suspect).toBe(true);
});

test("checks a new source against its own starting values", async () => {
  await send(new Map());
  expect(reply()?.suspect).toBe(true);
  const correct = source.replace("[72,96,131]", "[72000,96000,131000]");
  await send(new Map([["rate", 20]]), correct);
  expect(reply()?.suspect).toBe(false);
  await send(new Map([["rate", 20]]));
  expect(reply()?.suspect).toBe(true);
});

test("replies with null for a card that does not run", async () => {
  await send(new Map(), "<card><text>");
  expect(reply()).toBeNull();
});
