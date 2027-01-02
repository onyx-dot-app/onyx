import type { Message } from "@/app/app/types";
import { type Packet, PacketType } from "@/app/app/services/streamingModels";
import {
  answerPlainText,
  answerFindSegments,
  chatFindMatchAt,
  chatFindTexts,
  findChatMatches,
  findOccurrences,
  stepChatFindIndex,
} from "@/lib/chatFind/match";
import { mentionCall } from "@tests/setup/agentTestUtils";

function message(fields: Partial<Message> & Pick<Message, "nodeId">): Message {
  return {
    message: "",
    type: "user",
    files: [],
    toolCall: null,
    parentNodeId: null,
    packets: [],
    ...fields,
  };
}

function answerPackets(...deltas: string[]): Packet[] {
  return deltas.map((content, index) => ({
    placement: { turn_index: 0 },
    obj:
      index === 0
        ? { type: "message_start", id: "m", content, final_documents: null }
        : { type: "message_delta", content },
  }));
}

describe("findOccurrences", () => {
  it("ignores case and does not overlap", () => {
    expect(findOccurrences("Foo foo FOO", "foo")).toEqual([0, 4, 8]);
    expect(findOccurrences("aaaa", "aa")).toEqual([0, 2]);
  });

  it("finds a curly apostrophe from a straight one", () => {
    expect(findOccurrences("it’s here", "it's")).toEqual([0]);
  });

  it("finds nothing for an empty query", () => {
    expect(findOccurrences("text", "")).toEqual([]);
  });
});

describe("answerFindSegments", () => {
  it("keeps the text the answer shows, split at its blocks", () => {
    expect(
      answerFindSegments(
        "# Title\n\nSome **bold** `code` text[[1]](https://a.b).\n\n```py\nprint('x')\nprint('y')\n```"
      )
    ).toEqual([
      "Title",
      "Some bold code text",
      ".",
      "print('x')",
      "print('y')",
    ]);
  });

  it("searches a formatted link label, which renders as a link, not a chip", () => {
    expect(
      answerFindSegments(
        "[**[1]**](https://example.com) then [[1]](https://a.b)"
      )
    ).toEqual(["[1] then "]);
  });

  it("keeps a details summary and drops a callout marker", () => {
    expect(
      answerFindSegments(
        "> [!NOTE]\n> Mind the note.\n\n<details><summary>More note</summary>\n\nHidden note text.\n\n</details>"
      )
    ).toEqual(["Mind the note.", "More note", "Hidden note text."]);
  });

  it("skips a link that shows as an image", () => {
    expect(
      answerFindSegments("See [plot.png](/api/chat/file/abc) and [notes](/x).")
    ).toEqual(["See ", " and notes."]);
  });

  it("skips math", () => {
    expect(answerFindSegments("Area $$x^2$$ here")).toEqual(["Area ", " here"]);
  });

  it("skips a mermaid diagram but keeps a fence that is still open", () => {
    expect(answerFindSegments("Card:\n\n```dil\n<card>\n</card>\n```")).toEqual(
      ["Card:"]
    );
    expect(answerFindSegments("Card:\n\n```dil\n<card>")).toEqual(["Card:"]);
    expect(
      answerFindSegments("Flow:\n\n```mermaid\ngraph TD\n  A --> B\n```")
    ).toEqual(["Flow:"]);
    expect(answerFindSegments("Flow:\n\n```mermaid\ngraph TD\n")).toEqual([
      "Flow:",
      "graph TD",
    ]);
  });
});

describe("answerPlainText", () => {
  it.each([
    ["## Done\n\nAll **3** tests passed.", "Done All 3 tests passed."],
    ["- First\n- Second", "First Second"],
    ["Use `__init__` and `snake_case`", "Use __init__ and snake_case"],
    ["#1234 is open", "#1234 is open"],
    ["5 ** 2 ** 3 and 2 * 3 = 6", "5 ** 2 ** 3 and 2 * 3 = 6"],
    ["\\*production\\*", "*production*"],
    ["See [the docs](https://example.com)", "See the docs"],
    ["*First\nsecond*", "First second"],
    ["Done[[1]](https://a.b).", "Done."],
    ["Use `foo( )` here.", "Use foo( ) here."],
    ["Configuration:\n\n```\n.env\n```", "Configuration: .env"],
    ["Configuration:\n\n```\n! warning\n```", "Configuration: ! warning"],
    ["Shipped [[1]](https://a.b). Next", "Shipped. Next"],
    ["Run [[1]](https://a.b)`!deploy`", "Run !deploy"],
    ["Result: $$2 + 2 = 4$$ confirmed.", "Result: 2 + 2 = 4 confirmed."],
    ["$$\n1\n$$\n\n$$\n2\n$$", "1 2"],
    ["Flow:\n\n```mermaid\ngraph TD\n```", "Flow: graph TD"],
    [
      "Chart: ![](https://example.com/c.png) ![Sales](https://example.com/s.png) done",
      "Chart: done",
    ],
  ])("%j reads as %j", (input, expected) => {
    expect(answerPlainText(input)).toBe(expected);
  });
});

describe("findChatMatches", () => {
  const messages = [
    message({ nodeId: 1, message: "Where is the foo?" }),
    message({
      nodeId: 2,
      type: "assistant",
      parentNodeId: 1,
      packets: answerPackets("The foo is ", "next to **Foo** and `foo()`."),
    }),
    message({ nodeId: 3, message: "Thanks", parentNodeId: 2 }),
  ];

  it("counts the matches of each text in chat order", () => {
    const { entries, total } = findChatMatches(
      chatFindTexts(messages, null),
      "foo"
    );
    expect(total).toBe(4);
    expect(
      entries.map(({ scopeKey, start, count }) => ({ scopeKey, start, count }))
    ).toEqual([
      { scopeKey: "user:1", start: 0, count: 1 },
      { scopeKey: "answer:2", start: 1, count: 3 },
    ]);
  });

  it("maps an index to its scope, row and occurrence", () => {
    const { entries } = findChatMatches(chatFindTexts(messages, null), "foo");
    expect(chatFindMatchAt(entries, 3)).toEqual({
      scopeKey: "answer:2",
      rowId: "message-2",
      occurrence: 2,
    });
    expect(chatFindMatchAt(entries, 4)).toBeNull();
  });

  it("searches the named agents' answers in call order, before the chat agent's text", () => {
    const reply = message({
      nodeId: 2,
      type: "assistant",
      parentNodeId: 1,
      packets: [
        ...mentionCall(1, 8, "Travel says foo foo."),
        ...mentionCall(0, 7, "Budget says foo."),
        {
          placement: { turn_index: 1 },
          obj: {
            type: "message_start",
            id: "own",
            content: "And foo.",
            final_documents: null,
          },
        },
      ],
    });
    const { entries, total } = findChatMatches(
      chatFindTexts([reply], null),
      "foo"
    );
    expect(total).toBe(4);
    expect(entries.map(({ count }) => count)).toEqual([1, 2, 1]);
  });

  it("searches messages sent during a reply, in turn order", () => {
    const reply = message({
      nodeId: 2,
      type: "assistant",
      parentNodeId: 1,
      packets: [
        ...answerPackets("First foo."),
        {
          placement: { turn_index: 1 },
          obj: {
            type: "user_message",
            id: "u1",
            message: "foo again",
            mentions: [],
          },
        },
        {
          placement: { turn_index: 2 },
          obj: {
            type: "message_start",
            id: "m2",
            content: "Last foo.",
            final_documents: null,
          },
        },
      ],
    });
    const { entries } = findChatMatches(chatFindTexts([reply], null), "foo");
    expect(
      entries.map(({ scopeKey, occurrenceStart }) => ({
        scopeKey,
        occurrenceStart,
      }))
    ).toEqual([
      { scopeKey: "answer:2", occurrenceStart: 0 },
      { scopeKey: "inline:2:u1", occurrenceStart: 0 },
      { scopeKey: "answer:2", occurrenceStart: 1 },
    ]);
  });

  it("searches a typed answer to several questions of a turn once", () => {
    const question = (id: string): Packet[] => [
      {
        placement: { turn_index: 1 },
        obj: {
          type: "tool_question_request",
          agent_name: null,
          question_request_id: id,
          tool_call_id: `call-${id}`,
          questions: [],
        },
      },
      {
        placement: { turn_index: 1 },
        obj: {
          type: "tool_question_resolved",
          question_request_id: id,
          outcome: "answered",
          message: "use foo",
        },
      },
    ];
    const reply = message({
      nodeId: 2,
      type: "assistant",
      parentNodeId: 1,
      packets: [...question("q1"), ...question("q2")],
    });
    const { entries } = findChatMatches(chatFindTexts([reply], null), "foo");
    expect(entries.map(({ scopeKey }) => scopeKey)).toEqual([
      "inline:2:question:q1",
    ]);
  });

  it("skips answer text of a nested call", () => {
    const reply = message({
      nodeId: 2,
      type: "assistant",
      parentNodeId: 1,
      packets: [
        ...answerPackets("Main foo."),
        {
          placement: { turn_index: 0, sub_turn_index: 0 },
          obj: {
            type: "message_start",
            id: "child",
            content: "Child foo.",
            final_documents: null,
          },
        },
      ],
    });
    expect(findChatMatches(chatFindTexts([reply], null), "foo").total).toBe(1);
  });

  it("splits a user message at its mention chips", () => {
    const question = message({
      nodeId: 1,
      message: "use @lint now",
      mentions: [{ type: "skill", name: "lint" }],
    });
    const texts = chatFindTexts([question], null);
    expect(findChatMatches(texts, "e l").total).toBe(0);
    // The chip shows the bare name.
    expect(findChatMatches(texts, "lint").total).toBe(1);
    expect(findChatMatches(texts, "@lint").total).toBe(0);
  });

  it("finds user text as the bubble shows it, without Markdown delimiters", () => {
    const question = message({
      nodeId: 1,
      message: "# Plan\nmake **this** and `that` [work](https://x.y)",
    });
    const texts = chatFindTexts([question], null);
    expect(findChatMatches(texts, "Plan make this and that work").total).toBe(
      1
    );
    expect(findChatMatches(texts, "**").total).toBe(0);
    expect(findChatMatches(texts, "x.y").total).toBe(0);
  });

  it("keeps a literal code token and finds the recorded mention in prose", () => {
    const question = message({
      nodeId: 1,
      message: ["```", "/lint", "```", "use /lint now"].join("\n"),
      mentions: [{ type: "skill", name: "lint" }],
    });
    const texts = chatFindTexts([question], null);
    expect(findChatMatches(texts, "/lint").total).toBe(1);
    expect(findChatMatches(texts, "use /lint").total).toBe(0);
    expect(findChatMatches(texts, "lint").total).toBe(2);
  });

  it("searches every answer of a multi-model turn in the question's row", () => {
    const question = message({
      nodeId: 1,
      message: "Compare",
      childrenNodeIds: [2, 3],
    });
    const first = message({
      nodeId: 2,
      type: "assistant",
      parentNodeId: 1,
      modelDisplayName: "A",
      isMultiModelResponse: true,
      packets: answerPackets("alpha foo"),
    });
    const second = message({
      nodeId: 3,
      type: "assistant",
      parentNodeId: 1,
      modelDisplayName: "B",
      isMultiModelResponse: true,
      packets: answerPackets("beta foo"),
    });
    const tree = new Map([
      [1, question],
      [2, first],
      [3, second],
    ]);
    const { entries } = findChatMatches(
      chatFindTexts([question, first], tree),
      "foo"
    );
    expect(entries.map(({ scopeKey, rowId }) => ({ scopeKey, rowId }))).toEqual(
      [
        { scopeKey: "answer:2", rowId: "message-1" },
        { scopeKey: "answer:3", rowId: "message-1" },
      ]
    );
  });
});

describe("stepChatFindIndex", () => {
  it("wraps around both ends", () => {
    expect(stepChatFindIndex(2, 3, 1)).toBe(0);
    expect(stepChatFindIndex(0, 3, -1)).toBe(2);
    expect(stepChatFindIndex(0, 0, 1)).toBe(0);
  });
});
