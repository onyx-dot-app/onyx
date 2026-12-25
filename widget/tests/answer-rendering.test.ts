import {
  afterEach,
  beforeEach,
  describe,
  expect,
  it,
  mock,
  spyOn,
} from "bun:test";
import DOMPurify from "dompurify";
import { noChange, type TemplateResult } from "lit";
import { type ChildPart, PartType } from "lit/directive.js";
import { getDirectiveClass } from "lit/directive-helpers.js";
import { marked } from "marked";
import type { Packet } from "../src/types/api-types";
import type { ChatMessage } from "../src/types/widget-types";
import { OnyxChatWidget } from "../src/widget";

/** The parts of a directive that lit-html drives; its types keep them private. */
interface DrivenDirective {
  update(part: ChildPart, values: unknown[]): unknown;
}

/** The answer directives of a rendered template, in document order. */
function answersOf(value: unknown, inAnswer = false): unknown[] {
  if (Array.isArray(value)) return value.flatMap((v) => answersOf(v, inAnswer));
  if (typeof value !== "object" || value === null) return [];
  if (getDirectiveClass(value)) return inAnswer ? [value] : [];
  if (!("strings" in value)) return [];
  const { strings, values } = value as TemplateResult;
  return values.flatMap((item, index) =>
    answersOf(item, strings[index]?.includes('class="answer-body"'))
  );
}

/**
 * Renders a widget's messages again and again as lit-html does without a DOM:
 * a directive lives as long as its place in the list.
 */
function screenOf(widget: OnyxChatWidget) {
  let places: { directive: DrivenDirective; html: unknown }[] = [];
  return () => {
    places = answersOf(widget["renderMessages"]()).map((result, index) => {
      const Answer = getDirectiveClass(result);
      if (!Answer) throw new Error("An answer did not render a directive");
      const place = places[index] ?? {
        directive: new Answer({
          type: PartType.CHILD,
        }) as unknown as DrivenDirective,
        html: undefined,
      };
      const { values } = result as { values: unknown[] };
      const next = place.directive.update({} as ChildPart, values);
      if (next !== noChange)
        place.html = (next as { values: unknown[] }).values[0];
      return place;
    });
    return places.map(({ html }) => html);
  };
}

const answer = (id: number, content: string): ChatMessage => ({
  id,
  role: "assistant",
  content,
  timestamp: 0,
});

function widgetWith(messages: ChatMessage[]) {
  const widget = new OnyxChatWidget();
  widget["config"] = { backendUrl: "", includeCitations: true };
  widget["messages"] = messages;
  return widget;
}

describe("answer rendering", () => {
  // DOMPurify has no sanitizer without a DOM; this one marks what it returns.
  const sanitize = mock((dirty: string) => `clean:${dirty}`);
  beforeEach(() => {
    sanitize.mockClear();
    Object.assign(DOMPurify, { sanitize, addHook: () => {} });
  });
  afterEach(() => {
    Reflect.deleteProperty(DOMPurify, "sanitize");
    Reflect.deleteProperty(DOMPurify, "addHook");
    mock.restore();
  });

  it("parses and sanitizes only the streaming answer on each packet", () => {
    const parse = spyOn(marked, "parse");
    const history = [
      answer(1, "**one**"),
      answer(2, "two"),
      answer(3, "three"),
    ];
    const widget = widgetWith(history);
    const render = screenOf(widget);
    render();
    parse.mockClear();
    sanitize.mockClear();

    let content = "";
    for (let packet = 0; packet < 5; packet += 1) {
      content += "word ";
      widget["messages"] = [
        ...history,
        { ...answer(4, content), isStreaming: true },
      ];
      render();
    }

    expect(parse).toHaveBeenCalledTimes(5);
    expect(sanitize).toHaveBeenCalledTimes(5);
    expect(render()).toEqual([
      "clean:<p><strong>one</strong></p>\n",
      "clean:<p>two</p>\n",
      "clean:<p>three</p>\n",
      "clean:<p>word word word word word </p>\n",
    ]);
  });

  it("renumbers citations that arrive after the text", () => {
    const text = "Yes[[7]](https://docs.example.com/7).";
    const widget = widgetWith([{ ...answer(1, text), isStreaming: true }]);
    const render = screenOf(widget);
    expect(render()).toEqual(["clean:<p>Yes.</p>\n"]);

    widget["messages"] = [
      {
        ...answer(1, text),
        citations: [{ citation_number: 7, document_id: "d" }],
      },
    ];
    expect(render()).toEqual(["clean:<p>Yes<sup>[1]</sup>.</p>\n"]);
  });

  it("renders again when the internal config snapshot changes", () => {
    const widget = widgetWith([
      answer(1, "Yes[[7]](https://docs.example.com/7)."),
    ]);
    const render = screenOf(widget);
    expect(render()).toEqual(["clean:<p>Yes.</p>\n"]);

    widget["config"] = { backendUrl: "", includeCitations: false };
    expect(render()[0]).toContain('href="https://docs.example.com/7"');
  });
});

describe("packets of one network read", () => {
  afterEach(() => mock.restore());

  it("render once", async () => {
    const widget = widgetWith([]);
    const controller = new AbortController();
    widget["abortController"] = controller;
    const rendered: string[] = [];
    // The real render needs a DOM.
    spyOn(widget, "performUpdate" as never).mockImplementation((() => {
      widget.isUpdatePending = false;
      rendered.push(widget["messages"].map((m) => m.content).join());
    }) as never);
    widget["enableUpdating"](true);
    await widget.updateComplete;
    rendered.length = 0;

    await widget["followStream"](
      (async function* () {
        yield { obj: { type: "message_start" } } as Packet;
        for (const content of ["a", "b", "c", "d"])
          yield { obj: { type: "message_delta", content } } as Packet;
      })(),
      "session",
      "visitor",
      () => true,
      {
        message: null,
        userMessageId: null,
        assistantMessageId: 1,
        streamId: null,
        cursor: 0,
        messageAtCursor: null,
        ended: false,
      },
      () => {}
    );
    await widget.updateComplete;

    expect(rendered).toEqual(["abcd"]);
  });
});
