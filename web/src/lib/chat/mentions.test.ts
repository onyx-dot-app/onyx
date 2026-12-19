import {
  agentRejection,
  filterMentionEntries,
  placeMentions,
  requestMentions,
  trimComposedMessage,
  withAgentMention,
} from "@/lib/chat/mentions";
import { MAX_MENTIONS_PER_MESSAGE, type Mention } from "@/lib/chat/types";
import type { PickerSections } from "@/lib/skills/picker";
import { makeMemberIntegration } from "@tests/setup/memberIntegrationTestUtils";

const skill = (name: string): Mention => ({ type: "skill", name });
const at = (name: string, index: number) => ({ ...skill(name), index });

describe("filterMentionEntries", () => {
  const entries: PickerSections = {
    skills: ["review-kit:review", "acme:review-kit:plan", "onyx:pptx"].map(
      (name) => ({
        kind: "skill",
        name,
        path: "",
        description: "",
      })
    ),
    integrations: [],
  };
  const matches = (query: string) =>
    filterMentionEntries(entries, query).skills.map((skill) => skill.name);

  it("matches the start of any `:` segment of a name, ignoring case", () => {
    expect(matches("Rev")).toEqual([
      "review-kit:review",
      "acme:review-kit:plan",
    ]);
    expect(matches("pl")).toEqual(["acme:review-kit:plan"]);
    expect(matches("pptx")).toEqual(["onyx:pptx"]);
  });

  it("matches the rest of the name through a `:`", () => {
    expect(matches("review-kit:r")).toEqual(["review-kit:review"]);
    expect(matches("review-kit:p")).toEqual(["acme:review-kit:plan"]);
    expect(matches("acme:review-kit:p")).toEqual(["acme:review-kit:plan"]);
    expect(matches("kit:")).toEqual([]);
  });

  it("matches a plugin command by its name after `command-`", () => {
    const commands: PickerSections = {
      ...entries,
      skills: ["kit:command-review", "kit:review"].map((name) => ({
        kind: "skill",
        name,
        path: "",
        description: "",
      })),
    };
    const names = (query: string) =>
      filterMentionEntries(commands, query).skills.map((skill) => skill.name);
    expect(names("rev")).toEqual(["kit:command-review", "kit:review"]);
    expect(names("command-r")).toEqual(["kit:command-review"]);
  });

  it("keeps every skill for an empty query", () => {
    expect(matches("")).toHaveLength(entries.skills.length);
  });
});

describe("placeMentions", () => {
  it("keeps a mention at its index, next to any text", () => {
    expect(placeMentions("(/triage)x and /triage", [at("triage", 1)])).toEqual([
      at("triage", 1),
    ]);
  });

  it("keeps a plain `/name` beside a tile of the same skill as text", () => {
    expect(placeMentions("/triage then /triage", [at("triage", 13)])).toEqual([
      at("triage", 13),
    ]);
  });

  it("places a mention without an index on its first free `/name` at a word start", () => {
    const triage = skill("triage");
    const report = skill("pdf-report");
    expect(
      placeMentions("a/triagez, /pdf-report and /triage", [report, triage])
    ).toEqual([at("pdf-report", 11), at("triage", 27)]);
  });

  it("keeps a URL path or an email address as text when the name also starts a word", () => {
    expect(
      placeMentions(
        "see https://x.dev/review and x@gmail.com, /review /gmail",
        [skill("review"), skill("gmail")]
      )
    ).toEqual([at("review", 42), at("gmail", 50)]);
  });

  it("prefers an old message's standalone `@name` over a URL path", () => {
    expect(
      placeMentions("See https://x.dev/review and @review", [skill("review")])
    ).toEqual([at("review", 29)]);
    expect(
      placeMentions("https://review.example @review", [skill("review")])
    ).toEqual([at("review", 23)]);
    expect(
      placeMentions("https://example.com/(/review) @review", [skill("review")])
    ).toEqual([at("review", 30)]);
    expect(placeMentions('("/review")', [skill("review")])).toEqual([
      at("review", 2),
    ]);
  });

  it("places by UTF-16 index after an emoji", () => {
    expect(placeMentions("🚀 /triage", [skill("triage")])).toEqual([
      at("triage", 3),
    ]);
  });

  it("places a mention inside a word when no `/name` starts a word", () => {
    expect(placeMentions("a/triagez", [skill("triage")])).toEqual([
      at("triage", 1),
    ]);
  });

  it("places a mention whose index no longer holds its `/name` like one without", () => {
    expect(placeMentions("say /triage", [at("triage", 0)])).toEqual([
      at("triage", 4),
    ]);
  });

  it("places longer names first and never overlaps tiles", () => {
    expect(
      placeMentions("/code-review /code", [skill("code"), skill("code-review")])
    ).toEqual([at("code-review", 0), at("code", 13)]);
    expect(
      placeMentions("/code-review", [at("code-review", 0), skill("code")])
    ).toEqual([at("code-review", 0)]);
  });

  it("places a namespaced name without taking the start of a longer one", () => {
    expect(
      placeMentions("/kit:review-all then /kit:review", [
        skill("kit:review"),
        skill("kit:review-all"),
      ])
    ).toEqual([at("kit:review-all", 0), at("kit:review", 21)]);
  });

  it("places a mention on its `/name` before a plain `@name`", () => {
    expect(
      placeMentions("Compare @review with /review", [skill("review")])
    ).toEqual([at("review", 21)]);
  });

  it("gives a mention with no name no tile", () => {
    expect(
      placeMentions("use /Calendar", [
        { type: "integration", integration_id: 7, name: "" },
      ])
    ).toEqual([]);
  });

  it("places a mention of a message sent before `/` on its `@name`", () => {
    expect(
      placeMentions("use @triage on (@code)", [at("triage", 4), skill("code")])
    ).toEqual([at("triage", 4), at("code", 16)]);
  });

  it("drops a mention whose `/name` is gone", () => {
    expect(placeMentions("/b and /a", [skill("a"), skill("gone")])).toEqual([
      at("a", 7),
    ]);
  });
});

describe("integration mentions", () => {
  const calendar = {
    type: "integration",
    integration_id: 7,
    name: "Google Calendar",
  } as const;

  it("finds an integration by any word of its name", () => {
    const sections: PickerSections = {
      skills: [],
      integrations: [
        {
          kind: "integration",
          integration: makeMemberIntegration({
            id: 7,
            name: "Google Calendar",
          }),
        },
      ],
    };
    expect(filterMentionEntries(sections, "Cal").integrations).toHaveLength(1);
    expect(filterMentionEntries(sections, "goo").integrations).toHaveLength(1);
    expect(filterMentionEntries(sections, "endar").integrations).toEqual([]);
  });

  it("places a name with a space and keeps the integration id", () => {
    expect(placeMentions("use /Google Calendar now", [calendar])).toEqual([
      { ...calendar, index: 4 },
    ]);
  });

  it("sends an integration once, by id", () => {
    expect(
      requestMentions([
        { ...calendar, index: 0 },
        { ...calendar, name: "Calendar", index: 9 },
        skill("triage"),
      ])
    ).toEqual([calendar, skill("triage")]);
  });
});

describe("requestMentions", () => {
  it("sends each mention once, in order, without its index", () => {
    expect(
      requestMentions([at("b", 0), skill("a"), at("b", 9), at("a", 4)])
    ).toEqual([skill("b"), skill("a")]);
  });
});

describe("trimComposedMessage", () => {
  test("returns the same object when there is nothing to trim", () => {
    const composed = { message: "use /a", mentions: [at("a", 4)] };
    expect(trimComposedMessage(composed)).toBe(composed);
  });

  test("keeps each index when only the end is trimmed", () => {
    expect(
      trimComposedMessage({ message: "use /a \n", mentions: [at("a", 4)] })
    ).toEqual({ message: "use /a", mentions: [at("a", 4)] });
  });

  test("moves each picked mention by the whitespace removed at the start", () => {
    expect(
      trimComposedMessage({
        message: "  /a and /b ",
        mentions: [at("a", 2), at("b", 9)],
      })
    ).toEqual({ message: "/a and /b", mentions: [at("a", 0), at("b", 7)] });
  });

  test("moves a pick that comes after typed text of the same name", () => {
    // `/a` at 1 is typed text; the pick is the second one.
    expect(
      trimComposedMessage({ message: " /a /a", mentions: [at("a", 4)] })
    ).toEqual({ message: "/a /a", mentions: [at("a", 3)] });
  });

  test("leaves a mention without an index as it is", () => {
    expect(
      trimComposedMessage({ message: " hello", mentions: [skill("a")] })
    ).toEqual({ message: "hello", mentions: [skill("a")] });
  });
});

describe("agent mentions", () => {
  const recorded = { type: "agent", persona_id: 5, name: "Budget" } as const;

  it("resends a recorded agent mention as the agent, with no tile", () => {
    expect(requestMentions([skill("review"), recorded])).toEqual([
      skill("review"),
      { type: "agent", persona_id: 5 },
    ]);
    expect(placeMentions("ask /Budget", [recorded])).toEqual([]);
  });

  it("keeps the agent when the message has the most mentions", () => {
    const skills = Array.from({ length: MAX_MENTIONS_PER_MESSAGE }, (_, i) =>
      skill(`s${i}`)
    );
    expect(requestMentions(withAgentMention(skills, 5))).toContainEqual({
      type: "agent",
      persona_id: 5,
    });
  });

  it("names an agent refusal by its error code, not its status", () => {
    expect(agentRejection("AGENT_ACCESS_DENIED")).toBe("noAccess");
    expect(agentRejection("AGENT_IN_PROJECT_CHAT")).toBe("projectChat");
    expect(agentRejection("MULTIPLE_AGENT_MENTIONS")).toBe("oneAgent");
    expect(agentRejection("VALIDATION_ERROR")).toBeNull();
  });
});
