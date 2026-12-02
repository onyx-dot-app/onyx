import {
  detectPickerTrigger,
  flattenSections,
  type PickerSections,
} from "@/lib/skills/picker";

describe("detectPickerTrigger", () => {
  /** The text with the caret at its end. */
  const atEnd = (before: string) => ({ before, after: "" });

  it("returns null when no slash present", () => {
    expect(detectPickerTrigger(atEnd("hello world"), "/")).toBeNull();
  });

  it("matches a leading slash with empty query", () => {
    expect(detectPickerTrigger(atEnd("/"), "/")).toEqual({
      triggerIndex: 0,
      query: "",
      token: { before: "/", after: "" },
    });
  });

  it("matches a slash after whitespace", () => {
    expect(detectPickerTrigger(atEnd("hello /sl"), "/")).toEqual({
      triggerIndex: 6,
      query: "sl",
      token: { before: "/sl", after: "" },
    });
  });

  it("queries the whole word, through the caret to the next whitespace", () => {
    expect(
      detectPickerTrigger({ before: "hi /sl", after: "ack now" }, "/")
    ).toEqual({
      triggerIndex: 3,
      query: "slack",
      token: { before: "/sl", after: "ack" },
    });
    expect(detectPickerTrigger({ before: "/", after: "pptx" }, "/")).toEqual({
      triggerIndex: 0,
      query: "pptx",
      token: { before: "/", after: "pptx" },
    });
  });

  it("rejects a caret before the trigger", () => {
    expect(detectPickerTrigger({ before: "", after: "/pptx" }, "/")).toBeNull();
  });

  it("rejects a slash not preceded by whitespace", () => {
    expect(detectPickerTrigger(atEnd("http://x"), "/")).toBeNull();
  });

  it("rejects when query contains whitespace", () => {
    expect(detectPickerTrigger(atEnd("/foo bar"), "/")).toBeNull();
  });

  describe("with a `@` trigger", () => {
    it("matches a leading or space-preceded `@`", () => {
      expect(detectPickerTrigger(atEnd("@"), "@")).toEqual({
        triggerIndex: 0,
        query: "",
        token: { before: "@", after: "" },
      });
      expect(detectPickerTrigger(atEnd("use @code-re"), "@")).toEqual({
        triggerIndex: 4,
        query: "code-re",
        token: { before: "@code-re", after: "" },
      });
    });

    it("rejects a mid-word `@`, as in an email", () => {
      expect(detectPickerTrigger(atEnd("a@b"), "@")).toBeNull();
      expect(detectPickerTrigger(atEnd("@@b"), "@")).toBeNull();
      expect(detectPickerTrigger(atEnd("(@b"), "@")).toBeNull();
    });

    it("ignores `/` tokens", () => {
      expect(detectPickerTrigger(atEnd("/pptx"), "@")).toBeNull();
    });
  });
});

describe("flattenSections", () => {
  it("returns skills, then apps, then MCP servers in render order", () => {
    const sections: PickerSections = {
      skills: [
        { kind: "skill", slug: "a", name: "A", description: "" },
        { kind: "skill", slug: "b", name: "B", description: "" },
      ],
      apps: [
        {
          kind: "app",
          externalAppId: 3,
          name: "C",
          appType: "SLACK",
          authenticated: true,
        },
      ],
      mcpServers: [
        {
          kind: "mcp",
          mcpServerId: 4,
          name: "D",
          serverUrl: "https://d.example.com/mcp",
          authenticated: true,
        },
      ],
    };
    // Keyboard-nav indices are positional, so this order must match the
    // popover's render order exactly.
    expect(flattenSections(sections)).toEqual([
      sections.skills[0],
      sections.skills[1],
      sections.apps[0],
      sections.mcpServers[0],
    ]);
  });
});
