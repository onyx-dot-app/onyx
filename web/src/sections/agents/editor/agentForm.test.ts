import {
  agentFormValues,
  createRequest,
  tabPatch,
} from "@/sections/agents/editor/agentForm";

// The catalog lists no tool, so no switch shows: search is unavailable now,
// and the code tool never has a switch. The agent keeps both.
const stored = {
  ...agentFormValues(undefined, {}),
  enable_knowledge: true,
  kept_tools: [
    { id: 1, in_code_tool_id: "SearchTool" },
    { id: 9, in_code_tool_id: "PythonTool" },
  ],
};

test("Knowledge off removes an unavailable search tool and keeps the others", () => {
  const patch = tabPatch(
    "knowledge",
    { ...stored, enable_knowledge: false },
    stored,
    {},
    true
  );

  expect(patch.tool_ids).toEqual([9]);
});

test("a Knowledge save that keeps Knowledge on sends no tools", () => {
  const patch = tabPatch(
    "knowledge",
    { ...stored, document_set_ids: [3] },
    stored,
    {},
    true
  );

  expect(patch).toEqual({ document_set_ids: [3] });
});

test("a restored draft of the old editor creates the agent with all its fields", () => {
  const draft = {
    ...agentFormValues(undefined, {}),
    name: "Drafted agent",
    reminders: "Answer in English.",
    starter_messages: ["How do I reset my password?", "", "", ""],
  };

  expect(createRequest(draft, {}, true)).toMatchObject({
    name: "Drafted agent",
    task_prompt: "Answer in English.",
    starter_messages: [
      {
        message: "How do I reset my password?",
        name: "How do I reset my password?",
      },
    ],
  });
});
