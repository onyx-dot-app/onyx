import { render, screen, waitFor } from "@tests/setup/test-utils";
import { RunStep } from "@/lib/timeline/components/RunStep";
import { PythonToolRenderer } from "@/lib/timeline/chat/renderers/code/PythonToolRenderer";
import { RenderType } from "@/lib/timeline/chat/message/messageComponents/types";
import {
  PacketType,
  PythonToolPacket,
} from "@/app/app/services/streamingModels";

const MALICIOUS_CODE = '<img src="x" onerror="window.__pwned=1">';

test("escapes the code in highlighted lines", async () => {
  const packets: PythonToolPacket[] = [
    {
      placement: { turn_index: 0 },
      obj: { type: PacketType.PYTHON_TOOL_START, code: MALICIOUS_CODE },
    },
  ];

  const { container } = render(
    <PythonToolRenderer
      packets={packets}
      nestedCalls={[]}
      state={{}}
      onComplete={() => {}}
      renderType={RenderType.FULL}
      animate={false}
      stopPacketSeen={false}
    >
      {(results) => <section>{results[0]?.content}</section>}
    </PythonToolRenderer>
  );

  await waitFor(() =>
    expect(container.querySelector('span[style*="--shiki"]')).not.toBeNull()
  );
  expect(container.querySelector("img")).toBeNull();
  expect(container.textContent).toContain(MALICIOUS_CODE);
});

test.each([
  { stderr: "", error: false, title: "Ran Python" },
  {
    stderr: "ZeroDivisionError: division by zero",
    error: false,
    title: "Python code failed",
  },
  { stderr: "", error: true, title: "Python code failed" },
])(
  "a run with error output '$stderr' and error packet $error is titled $title",
  ({ stderr, error, title }) => {
    const placement = { turn_index: 0 };
    const packets: PythonToolPacket[] = [
      {
        placement,
        obj: { type: PacketType.PYTHON_TOOL_START, code: "print(1 / 0)" },
      },
      {
        placement,
        obj: {
          type: PacketType.PYTHON_TOOL_DELTA,
          stdout: "",
          stderr,
          file_ids: [],
        },
      },
    ];
    if (error) packets.push({ placement, obj: { type: PacketType.ERROR } });
    packets.push({ placement, obj: { type: PacketType.SECTION_END } });

    render(
      <PythonToolRenderer
        packets={packets}
        nestedCalls={[]}
        state={{}}
        onComplete={() => {}}
        renderType={RenderType.COMPACT}
        animate={false}
        stopPacketSeen={false}
      >
        {(results) => <>{results[0]?.doneStatus}</>}
      </PythonToolRenderer>
    );

    expect(screen.getByText(title)).toBeInTheDocument();
  }
);

test("a run that exited non-zero is titled as failed and shows its exit code", async () => {
  const placement = { turn_index: 0 };
  const packets: PythonToolPacket[] = [
    {
      placement,
      obj: { type: PacketType.PYTHON_TOOL_START, code: "exit(3)" },
    },
    {
      placement,
      obj: {
        type: PacketType.PYTHON_TOOL_DELTA,
        stdout: "",
        stderr: "",
        file_ids: [],
        exit_code: 3,
      },
    },
    { placement, obj: { type: PacketType.SECTION_END } },
  ];

  render(
    <PythonToolRenderer
      packets={packets}
      nestedCalls={[]}
      state={{}}
      onComplete={() => {}}
      renderType={RenderType.FULL}
      animate={false}
      stopPacketSeen
    >
      {(results) => (
        <section>
          <RunStep
            status="error"
            title={results[0]?.status ?? undefined}
            doneTitle={results[0]?.doneStatus ?? undefined}
          />
          {results[0]?.content}
        </section>
      )}
    </PythonToolRenderer>
  );

  expect(screen.getByText("Python code failed")).toBeInTheDocument();
  expect(screen.getByText("Exit code 3")).toBeInTheDocument();
  // The code highlights after its highlighter loads
  await waitFor(() =>
    expect(document.querySelector('span[style*="--shiki"]')).not.toBeNull()
  );
});
