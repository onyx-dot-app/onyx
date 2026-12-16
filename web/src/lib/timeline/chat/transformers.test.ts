import type { CustomToolErrorInfo } from "@onyx-ai/shared/api";
import type { OnyxDocument } from "@/lib/search/types";
import {
  expandCodeModeSteps,
  groupStepsByTurn,
  runStatus,
  toChatTimelineEntry,
  transformPacketGroups,
} from "@/lib/timeline/chat/transformers";
import {
  createInitialState,
  processPackets,
} from "@/lib/timeline/chat/hooks/packetProcessor";
import {
  CODE_MODE_TOOL_TYPE,
  type CodeModeStatus,
  CUSTOM_TOOL_ERROR_RESPONSE_TYPE,
  type ExecEnd,
  Packet,
  PacketType,
} from "@/app/app/services/streamingModels";
import type { TransformedStep } from "@/lib/timeline/chat/transformers";

// Mobile's chat/timeline/__tests__/transformers.test.ts mirrors these cases;
// keep the two in step.

function at(turn: number, tab = 0, sub?: number) {
  return { turn_index: turn, tab_index: tab, sub_turn_index: sub };
}

function observation(
  turn: number,
  cellId: number | null,
  body: Packet[],
  status?: CodeModeStatus
): Packet[] {
  return [
    {
      placement: at(turn),
      obj: {
        type: PacketType.CODE_MODE_START,
        code: "",
        cell_id: turn === 0 ? null : cellId,
      },
    },
    ...body,
    ...(status
      ? [
          {
            placement: at(turn),
            obj: {
              type: PacketType.CODE_MODE_DELTA,
              stdout: "",
              status,
              cell_id: cellId,
            },
          } as Packet,
          {
            placement: at(turn),
            obj: { type: PacketType.SECTION_END },
          } as Packet,
        ]
      : []),
  ];
}

function search(turn: number, sub: number, done: boolean): Packet[] {
  return [
    {
      placement: at(turn, 0, sub),
      obj: { type: PacketType.SEARCH_TOOL_START },
    },
    ...(done
      ? [
          {
            placement: at(turn, 0, sub),
            obj: { type: PacketType.SECTION_END },
          } as Packet,
        ]
      : []),
  ];
}

/** Timeline steps of a stream, grouped as the packet processor groups them. */
function stepsOf(packets: Packet[]) {
  return transformPacketGroups(
    processPackets(createInitialState(0), packets).toolGroups
  );
}

function expand(packets: Packet[]) {
  return groupStepsByTurn(expandCodeModeSteps(stepsOf(packets)).steps);
}

test("each call of a program is its own step, without the program", () => {
  const turns = expand(
    observation(
      0,
      1,
      [...search(0, 0, true), ...search(0, 1, true)],
      "completed"
    )
  );

  expect(turns.map((turn) => turn.steps.map((step) => step.key))).toEqual([
    ["0-0-0"],
    ["0-0-1"],
  ]);
  for (const turn of turns) {
    expect(turn.steps[0]!.packets[0]!.obj.type).toBe(
      PacketType.SEARCH_TOOL_START
    );
  }
});

test("a later observation replaces a running call in place", () => {
  const turns = expand([
    ...observation(0, 1, search(0, 0, false), "running"),
    { placement: at(1), obj: { type: PacketType.SEARCH_TOOL_START } },
    { placement: at(1), obj: { type: PacketType.SECTION_END } },
    ...observation(2, 1, search(2, 0, true), "completed"),
  ]);

  expect(turns.map((turn) => turn.steps.map((step) => step.key))).toEqual([
    ["0-0-0"],
    ["1-0"],
  ]);
  const call = turns[0]!.steps[0]!;
  expect(call.groupKey).toBe("2-0");
  expect(call.packets.some((p) => p.obj.type === PacketType.SECTION_END)).toBe(
    true
  );
});

test("a shorter report of a running call keeps the fuller one", () => {
  const queries: Packet = {
    placement: at(0, 0, 0),
    obj: { type: PacketType.SEARCH_TOOL_QUERIES_DELTA, queries: ["onyx"] },
  } as Packet;
  const turns = expand([
    ...observation(0, 1, [...search(0, 0, false), queries], "running"),
    ...observation(1, 1, search(1, 0, false), "running"),
  ]);

  const call = turns[0]!.steps[0]!;
  expect(call.groupKey).toBe("0-0");
  expect(call.packets.map((p) => p.obj.type)).toEqual([
    PacketType.SEARCH_TOOL_START,
    PacketType.SEARCH_TOOL_QUERIES_DELTA,
  ]);
});

test("a program without calls has no step", () => {
  const first = observation(0, 1, [], "running");
  expect(expand([...first, ...observation(1, 1, [])])).toEqual([]);

  const withCall = [...first, ...observation(1, 1, search(1, 0, true))];
  expect(expand(withCall).map((turn) => turn.steps.map((s) => s.key))).toEqual([
    ["0-0-0"],
  ]);
});

function stepKeys(packets: Packet[]) {
  return expand(packets).map((turn) => turn.steps.map((step) => step.key));
}

test.each(["failed", "timed_out"] as const)(
  "a program that ended as %s without a call is one failed step",
  (status) => {
    const { steps } = expandCodeModeSteps(
      stepsOf(observation(0, 1, [], status))
    );
    expect(steps.map((step) => step.key)).toEqual(["0-0"]);
    expect(toChatTimelineEntry(steps[0]!).status).toBe("error");
  }
);

test("a failed program whose cell made a call has no step of its own", () => {
  expect(stepKeys(observation(0, 1, search(0, 0, true), "failed"))).toEqual([
    ["0-0-0"],
  ]);
  expect(
    stepKeys([
      ...observation(0, 1, search(0, 0, true), "running"),
      ...observation(1, 1, [], "failed"),
    ])
  ).toEqual([["0-0-0"]]);
});

test("a program that fails after it yielded shows where it failed", () => {
  expect(
    stepKeys([
      ...observation(0, 1, [], "running"),
      { placement: at(1), obj: { type: PacketType.SEARCH_TOOL_START } },
      { placement: at(1), obj: { type: PacketType.SECTION_END } },
      ...observation(2, 1, [], "failed"),
    ])
  ).toEqual([["1-0"], ["2-0"]]);
});

test("a program works between calls until it returns", () => {
  const working = (packets: Packet[]) =>
    expandCodeModeSteps(stepsOf(packets)).codeModeWorking;

  expect(working(observation(0, 1, []))).toBe(true);
  expect(working(observation(0, 1, search(0, 0, false)))).toBe(false);
  expect(working(observation(0, 1, search(0, 0, true)))).toBe(true);
  expect(working(observation(0, 1, [], "completed"))).toBe(false);
  expect(working(observation(0, 1, search(0, 0, true), "running"))).toBe(false);
  expect(
    working([
      ...observation(0, 1, search(0, 0, false), "running"),
      ...observation(1, 1, []),
    ])
  ).toBe(false);
  expect(
    working([
      {
        placement: at(0),
        obj: {
          type: PacketType.TOOL_CALL_ARGUMENT_DELTA,
          tool_type: CODE_MODE_TOOL_TYPE,
          tool_id: "call-1",
          argument_deltas: { code: "x = 1" },
        },
      } as Packet,
    ])
  ).toBe(false);
  // A program with a direct sibling after it in the same turn.
  expect(
    working([
      ...observation(0, 1, search(0, 0, true)),
      ...search(0, 0, true).map((p) => ({ ...p, placement: at(0, 1) })),
    ])
  ).toBe(true);
});

test("steps keep their keys and objects when an earlier cell gains a call", () => {
  const first = [
    ...observation(0, 1, search(0, 0, true)),
    ...search(0, 0, true).map((p) => ({ ...p, placement: at(0, 1) })),
  ];
  let state = processPackets(createInitialState(0), first);
  const before = expandCodeModeSteps(
    transformPacketGroups(state.toolGroups)
  ).steps;
  state = processPackets(state, [...first, ...search(0, 1, true)]);
  const after = expandCodeModeSteps(
    transformPacketGroups(state.toolGroups)
  ).steps;

  expect(before.map((s) => s.key)).toEqual(["0-0-0", "0-1"]);
  // The new call sits with its cell, so the direct step moves; its key does not.
  expect(after.map((s) => s.key)).toEqual(["0-0-0", "0-0-1", "0-1"]);
  // The unchanged call keeps its step object, so memoized renderers skip it.
  expect(after[0]).toBe(before[0]);
});

test("direct parallel calls render as separate steps, in tab order", () => {
  const turns = expand([
    ...search(0, 0, true).map((p) => ({ ...p, placement: at(0, 1) })),
    ...search(0, 0, true).map((p) => ({ ...p, placement: at(0, 0) })),
  ]);

  expect(turns.map((turn) => turn.steps.map((step) => step.key))).toEqual([
    ["0-0"],
    ["0-1"],
  ]);
});

describe("toChatTimelineEntry status", () => {
  function execStep(end: Partial<ExecEnd>): TransformedStep {
    const packets: Packet[] = [
      {
        placement: at(0),
        obj: {
          type: PacketType.EXEC_COMMAND_START,
          cmd: "npm test",
          workdir: "/workspace/app",
        },
      },
      {
        placement: at(0),
        obj: {
          type: PacketType.EXEC_END,
          exit_code: 0,
          completion: "exited",
          session_id: null,
          wall_time_seconds: 1,
          truncated: false,
          output: "",
          error: null,
          ...end,
        },
      },
      { placement: at(0), obj: { type: PacketType.SECTION_END } },
    ];
    return {
      key: "0-0",
      groupKey: "0-0",
      turnIndex: 0,
      tabIndex: 0,
      packets,
      nestedCalls: [],
      streamPackets: packets,
      codeMode: null,
    };
  }

  it.each<[string, Partial<ExecEnd>, "done" | "error"]>([
    ["exit code 0", {}, "done"],
    ["a non-zero exit code", { exit_code: 1 }, "error"],
    ["a call error", { exit_code: null, output: null, error: "boom" }, "error"],
    ["a kill", { exit_code: null, completion: "signaled" }, "error"],
    ["a user stop", { exit_code: null, completion: "canceled" }, "done"],
  ])("a command with %s is %s", (_, end, status) => {
    expect(toChatTimelineEntry(execStep(end)).status).toBe(status);
  });

  function stdinStep(
    chars: string,
    end: Partial<ExecEnd> = {}
  ): TransformedStep {
    const packets: Packet[] = [
      {
        placement: at(0),
        obj: { type: PacketType.WRITE_STDIN_START, session_id: "pty-1", chars },
      },
      {
        placement: at(0),
        obj: {
          type: PacketType.EXEC_END,
          exit_code: 130,
          completion: "exited",
          session_id: null,
          wall_time_seconds: 0.2,
          truncated: false,
          output: "^C\n",
          error: null,
          ...end,
        },
      },
      { placement: at(0), obj: { type: PacketType.SECTION_END } },
    ];
    return { ...execStep({}), packets, streamPackets: packets };
  }

  it("a Ctrl+C that stops a running process is not a failure", () => {
    expect(toChatTimelineEntry(stdinStep("\u0003")).status).toBe("done");
  });

  it("Ctrl+C does not hide an unrelated exit code", () => {
    expect(
      toChatTimelineEntry(stdinStep("\u0003", { exit_code: 1 })).status
    ).toBe("error");
  });

  it("a deadline after Ctrl+C still fails", () => {
    expect(
      toChatTimelineEntry(
        stdinStep("\u0003", { completion: "deadline_exceeded" })
      ).status
    ).toBe("error");
  });

  it("a process that exits non-zero after other input still fails", () => {
    expect(toChatTimelineEntry(stdinStep("q\n")).status).toBe("error");
  });

  function customToolStep(error: CustomToolErrorInfo | null): TransformedStep {
    const packets: Packet[] = [
      {
        placement: at(0),
        obj: {
          type: PacketType.CUSTOM_TOOL_START,
          tool_name: "salesforce_search",
          display_name: "Search Salesforce",
        },
      },
      {
        placement: at(0),
        obj: {
          type: PacketType.CUSTOM_TOOL_DELTA,
          tool_name: "salesforce_search",
          response_type: "json",
          data: error ? null : { records: 1 },
          error,
        },
      },
      { placement: at(0), obj: { type: PacketType.SECTION_END } },
    ];
    return { ...execStep({}), packets, streamPackets: packets };
  }

  it.each<[string, CustomToolErrorInfo | null, "done" | "error"]>([
    ["a response", null, "done"],
    [
      "an auth error",
      {
        is_auth_error: true,
        is_unreachable: false,
        status_code: 401,
        message: "Sign in again",
      },
      "error",
    ],
    [
      "an unreachable server",
      {
        is_auth_error: false,
        is_unreachable: true,
        status_code: null,
        message: "Connection refused",
      },
      "error",
    ],
  ])("an external tool with %s is %s", (_, error, status) => {
    expect(toChatTimelineEntry(customToolStep(error)).status).toBe(status);
  });

  it("a call rejected without details is an error", () => {
    const step = customToolStep(null);
    const packets = step.packets.map((packet) =>
      packet.obj.type === PacketType.CUSTOM_TOOL_DELTA
        ? {
            ...packet,
            obj: {
              ...packet.obj,
              response_type: CUSTOM_TOOL_ERROR_RESPONSE_TYPE,
              data: null,
            },
          }
        : packet
    );
    expect(
      toChatTimelineEntry({ ...step, packets, streamPackets: packets }).status
    ).toBe("error");
  });
  function fetchStep(opened: boolean, ended: boolean): TransformedStep {
    const packets: Packet[] = [
      { placement: at(0), obj: { type: PacketType.FETCH_TOOL_START } },
      {
        placement: at(0),
        obj: { type: PacketType.FETCH_TOOL_URLS, urls: ["https://a.test"] },
      },
    ];
    if (opened)
      packets.push({
        placement: at(0),
        obj: {
          type: PacketType.FETCH_TOOL_DOCUMENTS,
          documents: [{ document_id: "a" } as OnyxDocument],
          urls: ["https://a.test"],
        },
      });
    if (ended)
      packets.push({ placement: at(0), obj: { type: PacketType.SECTION_END } });
    return { ...execStep({}), packets, streamPackets: packets };
  }

  it("a page fetch that a stop cut off is not a failure", () => {
    const state = processPackets(createInitialState(1), [
      ...fetchStep(false, false).packets,
      { placement: at(1), obj: { type: PacketType.STOP } },
    ]);
    const [step] = transformPacketGroups(state.toolGroups);
    expect(step && toChatTimelineEntry(step).status).toBe("done");
  });

  it.each<[string, boolean, boolean, "streaming" | "done" | "error"]>([
    ["opened its page", true, true, "done"],
    ["opened no page", false, true, "error"],
    ["still runs", false, false, "streaming"],
  ])("a page fetch that %s is %s", (_, opened, ended, status) => {
    expect(toChatTimelineEntry(fetchStep(opened, ended)).status).toBe(status);
  });

  it.each<[string, number | null | undefined, "done" | "error"]>([
    ["exited non-zero", 3, "error"],
    ["exited with zero", 0, "done"],
    ["has no exit code", null, "done"],
    ["comes from a server without exit codes", undefined, "done"],
  ])("a Python run that %s is %s", (_, exitCode, status) => {
    const packets: Packet[] = [
      {
        placement: at(0),
        obj: { type: PacketType.PYTHON_TOOL_START, code: "" },
      },
      {
        placement: at(0),
        obj: {
          type: PacketType.PYTHON_TOOL_DELTA,
          stdout: "",
          stderr: "",
          file_ids: [],
          exit_code: exitCode,
        },
      },
      { placement: at(0), obj: { type: PacketType.SECTION_END } },
    ];
    const step = { ...execStep({}), packets, streamPackets: packets };
    expect(toChatTimelineEntry(step).status).toBe(status);
  });

  it.each<[string, string | null, "done" | "error"]>([
    ["failed", "'limit' must be an integer.", "error"],
    ["failed with no text", "", "error"],
    ["found no rows", null, "done"],
  ])("a knowledge base query that %s is %s", (_, error, status) => {
    const packets: Packet[] = [
      { placement: at(0), obj: { type: PacketType.POSTGRES_TOOL_START } },
      {
        placement: at(0),
        obj: { type: PacketType.POSTGRES_TOOL_DOCUMENTS, documents: [], error },
      },
      { placement: at(0), obj: { type: PacketType.SECTION_END } },
    ];
    const step = { ...execStep({}), packets, streamPackets: packets };
    expect(toChatTimelineEntry(step).status).toBe(status);
  });
});

describe("research agent step status", () => {
  const start: Packet = {
    placement: at(0),
    obj: { type: PacketType.RESEARCH_AGENT_START, research_task: "Task" },
  };
  const failedSearch: Packet[] = [
    { placement: at(0, 0, 0), obj: { type: PacketType.SEARCH_TOOL_START } },
    { placement: at(0, 0, 0), obj: { type: PacketType.ERROR } },
  ];
  function statusOf(packets: Packet[]) {
    const [step] = stepsOf(packets);
    return step && toChatTimelineEntry(step).status;
  }

  it("a failed nested call does not fail or end the step", () => {
    expect(statusOf([start, ...failedSearch])).toBe("streaming");
    expect(
      statusOf([
        start,
        ...failedSearch,
        { placement: at(0), obj: { type: PacketType.SECTION_END } },
      ])
    ).toBe("done");
  });

  it("the step fails when its own call fails", () => {
    expect(
      statusOf([
        start,
        ...search(0, 0, true),
        { placement: at(0), obj: { type: PacketType.ERROR } },
      ])
    ).toBe("error");
  });

  it.each<[string, boolean, boolean, "streaming" | "done" | "stopped"]>([
    ["runs while the stream is open", false, false, "streaming"],
    ["is done once the stream ends", true, false, "done"],
    ["is stopped once the user stops it", true, true, "stopped"],
  ])("an unclosed step %s", (_, stopPacketSeen, userStopped, status) => {
    const [step] = stepsOf([start, ...search(0, 0, false)]);
    expect(step && runStatus(step.packets, stopPacketSeen, userStopped)).toBe(
      status
    );
  });

  it.each<[string, boolean, "done" | "stopped"]>([
    ["is done when the stream ended on its own", false, "done"],
    ["is stopped when the user stopped it", true, "stopped"],
  ])(
    "a step that only the end of the stream closed %s",
    (_, userStopped, status) => {
      const closedByStop: Packet = {
        placement: at(0),
        obj: { type: PacketType.SECTION_END, synthetic: true },
      };
      const [step] = stepsOf([start, ...search(0, 0, false), closedByStop]);
      expect(step && runStatus(step.packets, true, userStopped)).toBe(status);
    }
  );

  it("a step that finished before the stop stays done", () => {
    const [step] = stepsOf([
      start,
      ...search(0, 0, true),
      { placement: at(0), obj: { type: PacketType.SECTION_END } },
    ]);
    expect(step && runStatus(step.packets, true, true)).toBe("done");
  });
});

test.each(["approved", "rejected"] as const)(
  "a call that a wait call reports keeps its %s approval as one call",
  (outcome) => {
    // The call asks while execute_code's card shows the program; a wait card
    // reports how it ended, with an error.
    const call = (turn: number): Packet => ({
      placement: at(turn, 0, 0),
      obj: {
        type: PacketType.CUSTOM_TOOL_START,
        tool_name: "close_issue",
        display_name: "Close issue",
      },
    });
    const { steps } = expandCodeModeSteps(
      stepsOf([
        ...observation(
          0,
          1,
          [
            call(0),
            {
              placement: at(0, 0, 0),
              obj: {
                type: PacketType.TOOL_APPROVAL_REQUEST,
                approval_id: "approval",
                tool_call_id: "program:0",
                tool_name: "close_issue",
                display_name: "Close issue",
                arguments: {},
                agent_name: null,
              },
            },
            {
              placement: at(0, 0, 0),
              obj: {
                type: PacketType.TOOL_APPROVAL_RESOLVED,
                approval_id: "approval",
                outcome,
              },
            },
          ],
          "running"
        ),
        ...observation(
          1,
          1,
          [
            call(1),
            {
              placement: at(1, 0, 0),
              obj: { type: PacketType.ERROR, message: "Failed." },
            },
            { placement: at(1, 0, 0), obj: { type: PacketType.SECTION_END } },
          ],
          "completed"
        ),
      ])
    );

    const [step] = steps;
    expect(steps).toHaveLength(1);
    // Its approval keeps the placement of the report that shows the call.
    expect(
      new Set(
        step!.packets.map(
          (packet) =>
            `${packet.placement.turn_index}-${packet.placement.tab_index}`
        )
      )
    ).toEqual(new Set(["1-0"]));
    expect(
      step!.packets.filter(
        (packet) => packet.obj.type === PacketType.TOOL_APPROVAL_RESOLVED
      )
    ).toHaveLength(1);
  }
);

test("a call that a wait call reports keeps its answered form as one call", () => {
  const call = (turn: number): Packet => ({
    placement: at(turn, 0, 0),
    obj: {
      type: PacketType.CUSTOM_TOOL_START,
      tool_name: "create_event",
      display_name: "Create event",
    },
  });
  const { steps } = expandCodeModeSteps(
    stepsOf([
      ...observation(
        0,
        1,
        [
          call(0),
          {
            placement: at(0, 0, 0),
            obj: {
              type: PacketType.TOOL_QUESTION_REQUEST,
              question_request_id: "form",
              tool_call_id: "program",
              agent_name: null,
              elicitation: { server_name: "Calendar", message: "Book it" },
              questions: [
                {
                  id: "start",
                  header: "Start",
                  question: "Start",
                  options: [],
                  multi_select: false,
                  input: { type: "string" },
                },
              ],
            },
          },
          {
            placement: at(0, 0, 0),
            obj: {
              type: PacketType.TOOL_QUESTION_RESOLVED,
              question_request_id: "form",
              outcome: "declined",
              answered_via: "card",
              answers: null,
            },
          },
        ],
        "running"
      ),
      ...observation(
        1,
        1,
        [
          call(1),
          { placement: at(1, 0, 0), obj: { type: PacketType.SECTION_END } },
        ],
        "completed"
      ),
    ])
  );

  const [step] = steps;
  expect(steps).toHaveLength(1);
  expect(
    step!.packets
      .filter(
        (packet) =>
          packet.obj.type === PacketType.TOOL_QUESTION_REQUEST ||
          packet.obj.type === PacketType.TOOL_QUESTION_RESOLVED
      )
      .map((packet) => [packet.obj.type, packet.placement.turn_index])
  ).toEqual([
    [PacketType.TOOL_QUESTION_REQUEST, 1],
    [PacketType.TOOL_QUESTION_RESOLVED, 1],
  ]);
});
