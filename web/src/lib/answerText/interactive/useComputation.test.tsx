import { fireEvent, render, screen, waitFor } from "@tests/setup/test-utils";
import { createDilParser } from "@onyx-ai/dil/dilParser";
import { evaluateDil } from "@onyx-ai/dil/dilRuntime";
import { createSandbox } from "@onyx-ai/dil/sandbox";
import {
  requestCompute,
  type ComputeRequest,
  type Computed,
} from "@onyx-ai/dil/computeClient";
import { WidgetSendContext } from "@/lib/widgets/sendContext";
import { AnswerMarkdown } from "../components";

// jsdom cannot start the module worker. Run the same sandbox in the test.
jest.mock("@onyx-ai/dil/computeClient", () => ({ requestCompute: jest.fn() }));
let sandbox: Awaited<ReturnType<typeof createSandbox>>;
let broken = false;
beforeAll(async () => {
  // As lib/dil/jest.setup.cjs: a slow machine must not stop a short program.
  let time = 0;
  performance.now = () => ++time;
  sandbox = await createSandbox();
});
beforeEach(() => {
  broken = false;
  jest
    .mocked(requestCompute)
    .mockImplementation(
      ({
        request,
        done,
      }: {
        request: ComputeRequest;
        done: (result: Computed) => void;
      }) => {
        if (broken) return done(null);
        const { source, state, question } = request;
        queueMicrotask(() =>
          done(
            evaluateDil(
              createDilParser()(source),
              state,
              question,
              false,
              sandbox
            )
          )
        );
      }
    );
});

const card = `~~~dil
<card title="Inventory">
<slider id="weeks" label="Weeks" min={1} max={10} step={1} value={4}/>
<compute>let stock=0; for(let i=0;i<inputs.weeks;i++) stock+=5; return {stock};</compute>
<metric label="Stock" value={result.stock}/>
</card>
~~~`;

test("runs a compute block and runs it again when a control changes", async () => {
  render(<AnswerMarkdown content={card} />);
  expect(await screen.findByText("20")).toBeVisible();
  fireEvent.keyDown(screen.getByRole("slider", { name: "Weeks" }), {
    key: "ArrowRight",
  });
  expect(await screen.findByText("25")).toBeVisible();
});

test("shows the fallback when the computation fails", async () => {
  broken = true;
  render(<AnswerMarkdown content={card} />);
  expect(
    await screen.findByText(/This visual could not be shown/)
  ).toBeVisible();
});

test("a form keeps each typed letter and does not send while a computation runs", async () => {
  const waiting: (() => void)[] = [];
  const run = jest.mocked(requestCompute).getMockImplementation()!;
  render(
    <WidgetSendContext.Provider value={async () => true}>
      <AnswerMarkdown
        content={`~~~dil
<card title="Trip">
<input id="city" label="City" type="text" value=""/>
<compute>return {text: "Plan "+inputs.city};</compute>
<button label="Continue" send={result.text}/>
{@body const [n,setN]=DIL.useState(0)}<button label="Count" onClick={()=>setN(n+1)}/>
</card>
~~~`}
      />
    </WidgetSendContext.Provider>
  );
  const field = await screen.findByRole("textbox", { name: "City" });
  const send = screen.getByRole("button", { name: "Continue" });
  expect(send).toBeEnabled();
  jest
    .mocked(requestCompute)
    .mockImplementation((job) => void waiting.push(() => void run(job)));
  fireEvent.change(field, { target: { value: "R" } });
  await waitFor(() => expect(waiting).toHaveLength(1));
  expect(field).toHaveValue("R");
  expect(send).toBeDisabled();
  expect(screen.getByRole("button", { name: "Count" })).toBeDisabled();
  fireEvent.change(field, { target: { value: "Ro" } });
  await waitFor(() => expect(waiting).toHaveLength(2));
  expect(field).toHaveValue("Ro");
  waiting[1]!();
  await waitFor(() => expect(send).toBeEnabled());
  expect(field).toHaveValue("Ro");
});
