import { fireEvent, render, screen } from "@tests/setup/test-utils";
import { createDilParser } from "@onyx-ai/dil/dilParser";
import { evaluateDil } from "@onyx-ai/dil/dilRuntime";
import { createSandbox } from "@onyx-ai/dil/sandbox";
import {
  requestCompute,
  type ComputeRequest,
  type Computed,
} from "@onyx-ai/dil/computeClient";
import { AnswerMarkdown } from "../components";

// jsdom cannot start the module worker. Run the same sandbox in the test.
jest.mock("@onyx-ai/dil/computeClient", () => ({ requestCompute: jest.fn() }));
let sandbox: Awaited<ReturnType<typeof createSandbox>>;
let broken = false;
beforeAll(async () => {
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
