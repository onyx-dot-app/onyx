import {
  appendResponsePackets,
  responseChecklist,
} from "@onyx-ai/shared/utils";

it("reads an appended packet once across Activity, the response, and immutable batches", () => {
  const obj = jest.fn(() => ({ type: "message_delta" }));
  const text = {
    get obj() {
      return obj();
    },
  };
  const packets = [text];
  expect(responseChecklist(packets)).toBeNull();
  packets.push(text);
  expect(responseChecklist(packets)).toBeNull();
  expect(responseChecklist(appendResponsePackets(packets, [text]))).toBeNull();
  expect(responseChecklist(packets)).toBeNull();
  expect(obj).toHaveBeenCalledTimes(3);
});

it("preserves an explicit empty plan and reads replacement packets independently", () => {
  const snapshot = (plan: { step: string; status: string }[]) => ({
    obj: {
      type: "custom_tool_delta",
      tool_name: "update_plan",
      response_type: "checklist",
      data: { plan },
    },
  });
  const plan = [{ step: "Verify", status: "in_progress" }];
  const first = [snapshot(plan)];
  const cleared = appendResponsePackets(first, [snapshot([])]);
  expect(responseChecklist(cleared)).toEqual([]);
  expect(responseChecklist(first)).toEqual(plan);
  expect(responseChecklist([snapshot([])])).toEqual([]);
  expect(responseChecklist([{ obj: { type: "section_end" } }])).toBeNull();
});
