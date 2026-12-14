import { render, screen, setupUser } from "@tests/setup/test-utils";
import {
  type Packet,
  PacketType,
  type ToolQuestionRequest,
  type ToolQuestionResolved,
} from "@/app/app/services/streamingModels";
import type { ToolQuestionAnswer } from "@onyx-ai/shared/api";
import { RenderType } from "@/lib/timeline/chat/message/messageComponents/types";
import ToolQuestionCard from "@/lib/timeline/chat/message/messageComponents/ToolQuestionCard";
import { QuestionToolRenderer } from "@/lib/timeline/chat/renderers/question/QuestionToolRenderer";
import { RunStep } from "@/lib/timeline/components/RunStep";

const placement = { turn_index: 0, tab_index: 0 };

const form: ToolQuestionRequest = {
  type: PacketType.TOOL_QUESTION_REQUEST,
  agent_name: null,
  question_request_id: "form-1",
  tool_call_id: "call-1",
  elicitation: {
    server_name: "Google Workspace · Calendar",
    message: "Book a meeting",
  },
  questions: [
    {
      id: "start",
      header: "Start",
      question: "Start",
      options: [],
      multi_select: false,
      input: { type: "string", format: "date-time" },
    },
    {
      id: "note",
      header: "Note",
      question: "Note",
      options: [],
      multi_select: false,
      input: { type: "string" },
      optional: true,
    },
  ],
};

function resolved(
  outcome: ToolQuestionResolved["outcome"],
  answers: ToolQuestionAnswer[] | null = null
): ToolQuestionResolved {
  return {
    type: PacketType.TOOL_QUESTION_RESOLVED,
    question_request_id: form.question_request_id,
    outcome,
    answered_via: answers ? "card" : null,
    answers,
  };
}

/** The question call's step as the timeline shows it once the call ends,
 * open. */
function renderRecord(
  request: ToolQuestionRequest,
  resolution: ToolQuestionResolved
) {
  const packets: Packet[] = [
    { placement, obj: request },
    { placement, obj: resolution },
    { placement, obj: { type: PacketType.SECTION_END } },
  ];
  render(
    <QuestionToolRenderer
      packets={packets}
      nestedCalls={[]}
      state={{}}
      onComplete={() => {}}
      renderType={RenderType.FULL}
      animate={false}
      stopPacketSeen
    >
      {(steps) => (
        <RunStep
          status="done"
          title={steps[0]?.status ?? undefined}
          doneTitle={steps[0]?.doneStatus ?? undefined}
          body={steps[0]?.content}
          defaultExpanded
        />
      )}
    </QuestionToolRenderer>
  );
}

test("a declined form's record says Declined", () => {
  renderRecord(form, resolved("declined"));

  expect(screen.getByText("Declined")).toBeInTheDocument();
});

// Jest runs in America/Los_Angeles, eight hours behind UTC in December.
test("the record shows a date-time field's value in local time", () => {
  renderRecord(
    form,
    resolved("answered", [
      {
        question_id: "start",
        option_labels: [],
        user_note: null,
        value: "2026-12-10T22:30:45Z",
      },
    ])
  );

  expect(screen.getByText("2026-12-10 14:30")).toBeInTheDocument();
});

test("the record shows and counts the typed values of a form's fields", () => {
  renderRecord(
    form,
    resolved("answered", [
      {
        question_id: "start",
        option_labels: [],
        user_note: null,
        value: "2026-12-10T22:30:45Z",
      },
      {
        question_id: "note",
        option_labels: [],
        user_note: null,
        value: "Thanks",
      },
    ])
  );

  expect(screen.getByText("Answered 2 questions")).toBeInTheDocument();
  expect(screen.getByText("Thanks")).toBeInTheDocument();
});

test("a background agent's waiting card names the agent, and its record does not", () => {
  const request = { ...form, agent_name: "planner" };
  const { unmount } = render(<ToolQuestionCard request={request} />);
  expect(screen.getByText("planner wants your answer")).toBeVisible();
  unmount();

  renderRecord(request, resolved("declined"));
  expect(screen.queryByText("planner wants your answer")).toBeNull();
});

test("a waiting card that the dock swaps out keeps its unsent answers", async () => {
  const user = setupUser();
  const request: ToolQuestionRequest = {
    ...form,
    question_request_id: "form-draft",
    questions: [form.questions[1]!],
  };
  const { unmount } = render(<ToolQuestionCard request={request} />);
  await user.type(screen.getByRole("textbox"), "Later");
  unmount();

  render(<ToolQuestionCard request={request} />);
  expect(screen.getByRole("textbox")).toHaveValue("Later");
});
