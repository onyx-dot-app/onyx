import { render, screen, waitFor } from "@tests/setup/test-utils";
import { toPlainString } from "@opal/components/text/InlineMarkdown";
import {
  type CustomToolPacket,
  CUSTOM_TOOL_ERROR_RESPONSE_TYPE,
  PacketType,
} from "@/app/app/services/streamingModels";
import { RenderType } from "@/lib/timeline/chat/message/messageComponents/types";
import { findRenderer } from "@/lib/timeline/chat/message/messageComponents/renderMessageComponent";
import { ScheduledTaskToolRenderer } from "@/lib/timeline/chat/renderers/scheduledTasks/ScheduledTaskToolRenderer";
import { revalidateScheduledRunViews } from "@/lib/scheduledTasks/hooks";

jest.mock("@/lib/scheduledTasks/hooks", () => ({
  ...jest.requireActual("@/lib/scheduledTasks/hooks"),
  revalidateScheduledRunViews: jest.fn().mockResolvedValue(undefined),
}));

const placement = { turn_index: 0, tab_index: 0 };

function task(id: string, title: string) {
  return {
    id,
    title,
    prompt: "Summarize my inbox",
    schedule: "FREQ=DAILY",
    display_schedule: `Every day at 9:00 AM (${title})`,
    default_timezone: "UTC",
    is_enabled: true,
    schedule_status: "active",
    next_run_time: "2026-12-03T09:00:00Z",
    last_run_time: null,
    updated_at: "2026-12-02T09:00:00Z",
    url: `/app/scheduled-tasks/${id}`,
  };
}

function call(
  toolName: string,
  result: { data?: string; failed?: boolean } | null
): CustomToolPacket[] {
  const packets: CustomToolPacket[] = [
    {
      placement,
      obj: {
        type: PacketType.CUSTOM_TOOL_START,
        tool_name: toolName,
        display_name: toolName,
      },
    },
    {
      placement,
      obj: {
        type: PacketType.CUSTOM_TOOL_ARGS,
        tool_name: toolName,
        tool_args: {},
      },
    },
  ];
  if (result === null) return packets;
  packets.push(
    {
      placement,
      obj: {
        type: PacketType.CUSTOM_TOOL_DELTA,
        tool_name: toolName,
        response_type: result.failed ? CUSTOM_TOOL_ERROR_RESPONSE_TYPE : "text",
        data: result.data,
      },
    },
    { placement, obj: { type: PacketType.SECTION_END } }
  );
  return packets;
}

function renderStep(packets: CustomToolPacket[]) {
  render(
    <ScheduledTaskToolRenderer
      packets={packets}
      nestedCalls={[]}
      state={{}}
      onComplete={jest.fn()}
      renderType={RenderType.FULL}
      animate={false}
      stopPacketSeen={false}
    >
      {(results) => (
        <div>
          {results.map((result, index) => (
            <div key={index}>
              <span data-testid="status">
                {toPlainString(result.status ?? "")}
              </span>
              {result.content}
            </div>
          ))}
        </div>
      )}
    </ScheduledTaskToolRenderer>
  );
}

beforeEach(() => {
  jest.mocked(revalidateScheduledRunViews).mockClear();
});

test.each([
  "CronCreate",
  "CronList",
  "CronDelete",
  "automations_create",
  "automations_update",
  "automations_peek",
  "automations_run_now",
])("routes %s to the scheduled task step", (toolName) => {
  expect(findRenderer({ packets: call(toolName, null) })).toBe(
    ScheduledTaskToolRenderer
  );
});

test("a CronList start packet with a tool_id does not route to the step", () => {
  const custom: CustomToolPacket[] = [
    {
      placement,
      obj: {
        type: PacketType.CUSTOM_TOOL_START,
        tool_name: "CronList",
        display_name: "CronList",
        tool_id: 7,
      },
    },
    ...call("CronList", null).slice(1),
  ];
  expect(findRenderer({ packets: custom })).not.toBe(ScheduledTaskToolRenderer);
});

test("a created task shows its name, schedule, next run and link", async () => {
  renderStep(
    call("CronCreate", {
      data: JSON.stringify({
        message: "Created",
        task: task("task-1", "Inbox digest"),
      }),
    })
  );

  expect(screen.getByTestId("status")).toHaveTextContent(
    "Created a scheduled task"
  );
  expect(screen.getByText("Inbox digest")).toBeInTheDocument();
  const description = screen.getByText(/Every day at 9:00 AM \(Inbox digest\)/);
  expect(description).toHaveTextContent("Next run");
  expect(description).toHaveTextContent("2026");
  expect(screen.getByRole("link", { name: "Open" })).toHaveAttribute(
    "href",
    "/app/scheduled-tasks/task-1"
  );
  await waitFor(() =>
    expect(revalidateScheduledRunViews).toHaveBeenCalledWith("task-1")
  );
});

test("a peek result shows every task and refreshes nothing", () => {
  renderStep(
    call("automations_peek", {
      data: JSON.stringify({
        message: "2 automations",
        automations: [task("a", "First task"), task("b", "Second task")],
      }),
    })
  );

  expect(screen.getByText("First task")).toBeInTheDocument();
  expect(screen.getByText("Second task")).toBeInTheDocument();
  expect(screen.getAllByRole("link", { name: "Open" })).toHaveLength(2);
  expect(revalidateScheduledRunViews).not.toHaveBeenCalled();
});

test("a deleted task says so and refreshes its caches", async () => {
  renderStep(
    call("CronDelete", {
      data: JSON.stringify({ message: "Deleted", id: "task-9" }),
    })
  );

  expect(screen.getByTestId("status")).toHaveTextContent(
    "Deleted the scheduled task"
  );
  await waitFor(() =>
    expect(revalidateScheduledRunViews).toHaveBeenCalledWith("task-9")
  );
});

test("a malformed result shows the done state without tasks", () => {
  renderStep(call("automations_update", { data: "{not json" }));

  expect(screen.getByTestId("status")).toHaveTextContent(
    "Updated the scheduled task"
  );
  expect(screen.queryByRole("link")).not.toBeInTheDocument();
  expect(revalidateScheduledRunViews).not.toHaveBeenCalled();
});

test("the next run shows in the task's time zone and names it", () => {
  renderStep(
    call("CronCreate", {
      data: JSON.stringify({
        message: "Created",
        task: {
          ...task("task-3", "Tokyo digest"),
          default_timezone: "Asia/Tokyo",
        },
      }),
    })
  );

  // 09:00 UTC is 18:00 in Tokyo.
  const description = screen.getByText(/Every day at 9:00 AM \(Tokyo digest\)/);
  expect(description).toHaveTextContent(/(6:00\s?PM|18:00)/);
  expect(description).toHaveTextContent("Asia/Tokyo");
});

test("a paused task says so instead of its next run", () => {
  renderStep(
    call("automations_update", {
      data: JSON.stringify({
        message: "Updated",
        automation: {
          ...task("task-2", "Paused digest"),
          is_enabled: false,
          schedule_status: "paused",
        },
      }),
    })
  );

  const description = screen.getByText(
    /Every day at 9:00 AM \(Paused digest\)/
  );
  expect(description).toHaveTextContent("Paused");
  expect(description).not.toHaveTextContent("Next run");
});

test.each(["rejected", "disabled", "cancelled"])(
  "a call whose approval was %s did not run",
  (outcome) => {
    const [start, args] = call("CronCreate", null);
    renderStep([
      start!,
      args!,
      {
        placement,
        obj: {
          type: PacketType.TOOL_APPROVAL_REQUEST,
          approval_id: "a1",
          tool_call_id: "call-1",
          tool_name: "CronCreate",
          display_name: "Create scheduled task",
          arguments: {},
          agent_name: null,
        },
      },
      {
        placement,
        obj: {
          type: PacketType.TOOL_APPROVAL_RESOLVED,
          approval_id: "a1",
          outcome,
        },
      },
      { placement, obj: { type: PacketType.SECTION_END } },
    ] as unknown as CustomToolPacket[]);

    expect(screen.getByTestId("status")).toHaveTextContent("Canceled");
    expect(revalidateScheduledRunViews).not.toHaveBeenCalled();
  }
);

test("a call that a Stop ended before its result was canceled", () => {
  // A Stop adds a section end to a call with no result.
  renderStep([
    ...call("automations_update", null),
    { placement, obj: { type: PacketType.SECTION_END } },
  ]);

  expect(screen.getByTestId("status")).toHaveTextContent("Canceled");
  expect(revalidateScheduledRunViews).not.toHaveBeenCalled();
});

test("a failed call shows the failed state", () => {
  renderStep(call("CronCreate", { failed: true }));

  expect(screen.getByTestId("status")).toHaveTextContent(
    "Could not create the scheduled task"
  );
});

test("a call that waits shows the running state", () => {
  renderStep(call("CronCreate", null));

  expect(screen.getByTestId("status")).toHaveTextContent(
    "Creating a scheduled task"
  );
});
