import {
  filterMentionEntries,
  placeMentions,
  requestMentions,
} from "@/lib/chat/mentions";
import type { Mention } from "@/lib/chat/types";
import type { PickerSections } from "@/lib/skills/picker";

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
    apps: [],
    mcpServers: [],
  };
  const matches = (query: string) =>
    filterMentionEntries(entries, query).skills.map((skill) => skill.name);

  it("matches the last `:` segment of a name, ignoring case", () => {
    expect(matches("Rev")).toEqual(["review-kit:review"]);
    expect(matches("pl")).toEqual(["acme:review-kit:plan"]);
  });

  it("matches the full name through a `:`", () => {
    expect(matches("review-kit:")).toEqual(["review-kit:review"]);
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
});

describe("placeMentions", () => {
  it("keeps a mention at its index, next to any text", () => {
    expect(placeMentions("(@triage)x and @triage", [at("triage", 1)])).toEqual([
      at("triage", 1),
    ]);
  });

  it("keeps a plain `@name` beside a tile of the same skill as text", () => {
    expect(placeMentions("@triage then @triage", [at("triage", 13)])).toEqual([
      at("triage", 13),
    ]);
  });

  it("places a mention without an index on its first free `@name`", () => {
    const triage = skill("triage");
    const report = skill("pdf-report");
    expect(
      placeMentions("a@triagez, @pdf-report and @triage", [report, triage])
    ).toEqual([at("triage", 1), at("pdf-report", 11)]);
  });

  it("places a mention whose index no longer holds its `@name` like one without", () => {
    expect(placeMentions("say @triage", [at("triage", 0)])).toEqual([
      at("triage", 4),
    ]);
  });

  it("places longer names first and never overlaps tiles", () => {
    expect(
      placeMentions("@code-review @code", [skill("code"), skill("code-review")])
    ).toEqual([at("code-review", 0), at("code", 13)]);
    expect(
      placeMentions("@code-review", [at("code-review", 0), skill("code")])
    ).toEqual([at("code-review", 0)]);
  });

  it("places a namespaced name without taking the start of a longer one", () => {
    expect(
      placeMentions("@kit:review-all then @kit:review", [
        skill("kit:review"),
        skill("kit:review-all"),
      ])
    ).toEqual([at("kit:review-all", 0), at("kit:review", 21)]);
  });

  it("drops a mention whose `@name` is gone", () => {
    expect(placeMentions("@b and @a", [skill("a"), skill("gone")])).toEqual([
      at("a", 7),
    ]);
  });
});

describe("requestMentions", () => {
  it("sends each mention once, in order, without its index", () => {
    expect(
      requestMentions([at("b", 0), skill("a"), at("b", 9), at("a", 4)])
    ).toEqual([skill("b"), skill("a")]);
  });
});
