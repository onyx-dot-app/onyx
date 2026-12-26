import { describe, expect, it } from "@jest/globals";

import { type Packet } from "@/chat/streamingModels";
import {
  isPythonToolPackets,
  isSearchToolPackets,
} from "@/chat/timeline/packetHelpers";
import {
  isActualToolCallPacket,
  isDisplayPacket,
  isToolPacket,
} from "@/chat/timeline/packetUtils";
import {
  getToolName,
  isToolComplete,
  parseToolKey,
} from "@/chat/timeline/toolDisplay";

import { makePlacedPacket } from "../../__tests__/fixtures";

const reasoning: Packet = makePlacedPacket({ type: "reasoning_start" });
const searchInternet: Packet = makePlacedPacket({
  type: "search_tool_start",
  is_internet_search: true,
});
const searchInternal: Packet = makePlacedPacket({ type: "search_tool_start" });
const message: Packet = makePlacedPacket({
  type: "message_start",
  id: "m",
  content: "",
  final_documents: null,
});
const sectionEnd: Packet = makePlacedPacket({ type: "section_end" });

describe("packetUtils / packetHelpers", () => {
  it("classifies tool vs non-tool packets", () => {
    expect(isToolPacket(reasoning)).toBe(true);
    expect(isToolPacket(message)).toBe(false);
    expect(isToolPacket(sectionEnd, true)).toBe(true);
    expect(isToolPacket(sectionEnd, false)).toBe(false);
  });

  it("excludes reasoning from actual tool calls", () => {
    expect(isActualToolCallPacket(reasoning)).toBe(false);
    expect(isActualToolCallPacket(searchInternal)).toBe(true);
  });

  it("identifies display packets", () => {
    expect(isDisplayPacket(message)).toBe(true);
    expect(isDisplayPacket(reasoning)).toBe(false);
    expect(
      isDisplayPacket(makePlacedPacket({ type: "image_generation_start" })),
    ).toBe(false);
  });

  it("has per-family predicates", () => {
    expect(isSearchToolPackets([searchInternal])).toBe(true);
    expect(
      isPythonToolPackets([
        makePlacedPacket({ type: "python_tool_start", code: "x" }),
      ]),
    ).toBe(true);
  });
});

describe("toolDisplay", () => {
  it("parses a tool key", () => {
    expect(parseToolKey("2-3")).toEqual({ turn_index: 2, tab_index: 3 });
    expect(parseToolKey("bad")).toEqual({ turn_index: NaN, tab_index: 0 });
  });

  it("names tools, discriminating internet vs internal search", () => {
    expect(getToolName([reasoning])).toBe("Thinking");
    expect(getToolName([searchInternet])).toBe("Web Search");
    expect(getToolName([searchInternal])).toBe("Internal Search");
    expect(getToolName([])).toBe("Tool");
    expect(
      getToolName([
        makePlacedPacket({
          type: "custom_tool_start",
          tool_name: "mcp__my__srv__create_issue",
          display_name: "create_issue",
        }),
      ]),
    ).toBe("create_issue");
    // Servers that predate display names send only the tool name.
    expect(
      getToolName([
        makePlacedPacket({ type: "custom_tool_start", tool_name: "lookup" }),
      ]),
    ).toBe("lookup");
  });

  it("detects completion", () => {
    expect(isToolComplete([reasoning, sectionEnd])).toBe(true);
    expect(isToolComplete([reasoning])).toBe(false);
  });
});
