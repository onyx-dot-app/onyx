import { useState } from "react";
import {
  act,
  fireEvent,
  render,
  screen,
  setupUser,
} from "@tests/setup/test-utils";
import type { PlacedMention } from "@/lib/chat/types";
import type { PickerSections } from "@/lib/skills/picker";
import PromptInput from "@/sections/input/PromptInput";

const SKILLS: PickerSections = {
  skills: [
    { name: "pptx", forEveryone: true },
    { name: "code-review", forEveryone: false },
  ].map(({ name, forEveryone }) => ({
    kind: "skill",
    name,
    path: "",
    description: "",
    forEveryone,
  })),
  integrations: [],
};
let mockSkills = SKILLS;
let mockValues: Record<string, string> | undefined;
jest.mock("@/lib/agents/hooks", () => ({
  usePlaceholderValues: (enabled: boolean) =>
    enabled ? mockValues : undefined,
}));
jest.mock("@/lib/skills/hooks", () => ({
  ...jest.requireActual<typeof import("@/lib/skills/hooks")>(
    "@/lib/skills/hooks"
  ),
  useChatSkills: () => ({
    entries: mockSkills,
    onInputFocus: () => undefined,
    loaded: true,
  }),
}));

let changes: { text: string; mentions: PlacedMention[] }[] = [];

function Field({
  initial,
  picks,
  savedPicks = [],
  shared,
  placeholders,
}: {
  initial: string;
  /** Pass picks, as a form that saves them does. */
  picks?: boolean;
  savedPicks?: PlacedMention[];
  shared?: boolean;
  placeholders?: "agent" | "system";
}) {
  const [value, setValue] = useState(initial);
  const [mentions, setMentions] = useState<PlacedMention[]>(savedPicks);
  return (
    <PromptInput
      value={value}
      shared={shared}
      placeholders={placeholders}
      mentions={picks ? mentions : undefined}
      onChange={(text, next) => {
        changes.push({ text, mentions: next });
        setValue(text);
        setMentions(next);
      }}
      placeholder="Describe the task"
    />
  );
}

const box = () => screen.getByRole("textbox");
const tiles = () =>
  Array.from(box().querySelectorAll('[data-mention-type="skill"]'));
const skillTiles = () => tiles().map((tile) => tile.textContent);
const tileWarnings = () =>
  Object.fromEntries(
    tiles().map((tile) => [
      tile.textContent,
      tile.classList.contains("bg-status-warning-01")
        ? tile.getAttribute("aria-description")
        : null,
    ])
  );
const MISSING =
  "You do not have this skill. Remove it, or ask an admin for access.";
const UNKNOWN = "Invalid placeholder. It stays as text.";
const GUIDANCE = "Onyx puts its own guidance here.";

/** The names of the placeholders, without their braces. */
const names = () =>
  Array.from(
    box().querySelectorAll<HTMLElement>(
      '[data-md~="placeholder"]:not([data-md~="edge"])'
    )
  );
function firstName(): HTMLElement {
  const [name] = names();
  if (!name) throw new Error("No placeholder");
  return name;
}
/** Each placeholder token, and the tooltip a hover over its name shows. */
const hoverPlaceholders = () =>
  names().map((name) => {
    fireEvent.pointerOver(name);
    const marks = box().querySelectorAll("[data-placeholder-hover]");
    return [
      Array.from(marks, (mark) => mark.textContent).join(""),
      screen.getByRole("tooltip").textContent,
    ];
  });

/** Types `text`, where `{{` is one literal `{`, and returns the open menu. */
async function openMenu(text: string) {
  const user = setupUser();
  await user.type(box(), text);
  return { user, menu: await screen.findByTestId("skill-picker-popover") };
}

// jsdom has no layout; the `/` menu anchors at the caret's rect.
const rangeRect = Range.prototype.getBoundingClientRect;
const rangeRects = Range.prototype.getClientRects;
const scrollIntoView = Element.prototype.scrollIntoView;
beforeAll(() => {
  // The menu scrolls its highlighted row into view.
  Element.prototype.scrollIntoView = () => undefined;
  Range.prototype.getBoundingClientRect = () => new DOMRect();
  // SAFETY: the code reads only `[0]` of the list, which is absent here.
  Range.prototype.getClientRects = () => [] as unknown as DOMRectList;
});
afterAll(() => {
  Range.prototype.getBoundingClientRect = rangeRect;
  Range.prototype.getClientRects = rangeRects;
  Element.prototype.scrollIntoView = scrollIntoView;
});

beforeEach(() => {
  changes = [];
  mockSkills = SKILLS;
  mockValues = { name: "Dana", email: "dana@example.com" };
});

it("shows the skills that saved instructions name as tiles", () => {
  render(<Field initial="Use /pptx, not /unknown or a/code-review." />);

  expect(skillTiles()).toEqual(["pptx"]);
  expect(box()).toHaveTextContent("Use pptx, not /unknown or a/code-review.");
  expect(box()).not.toHaveFocus();
  expect(changes).toEqual([]);
});

it("keeps the saved text on an undo before any edit", async () => {
  render(<Field initial="Use /pptx." />);
  const user = setupUser();
  await user.click(box());
  await user.keyboard("{Control>}z{/Control}");

  expect(box()).toHaveTextContent("Use pptx.");
  expect(changes).toEqual([]);

  await user.keyboard("!{Control>}z{/Control}");
  expect(changes.at(-1)?.text).toBe("Use /pptx.");
});

it("reads a field as empty when the browser leaves its last newline", () => {
  render(<Field initial={"Be **brief**\n"} />);
  // Chrome's select-all and delete.
  box().textContent = "\n";
  fireEvent.input(box());

  expect(box()).toBeEmptyDOMElement();
  expect(changes.at(-1)?.text).toBe("");
});

it("keeps a saved skill and integration of the same name apart", () => {
  const picks: PlacedMention[] = [
    { type: "integration", integration_id: 7, name: "review", index: 0 },
    { type: "skill", name: "review", index: 0 },
  ];
  render(<Field initial="/review then /review" picks savedPicks={picks} />);
  box().append("!");
  fireEvent.input(box());

  expect(changes.at(-1)?.mentions).toEqual([
    { type: "integration", integration_id: 7, name: "review", index: 0 },
    { type: "skill", name: "review", index: 13 },
  ]);
});

it("puts a skill picked from the `/` menu in the text as `/name`", async () => {
  render(<Field initial="" picks />);
  const { user, menu } = await openMenu("Make a deck with /pp");
  expect(menu).toHaveTextContent("/pptx");
  await user.keyboard("{Enter}");

  expect(skillTiles()).toEqual(["pptx"]);
  expect(changes.at(-1)).toEqual({
    text: "Make a deck with /pptx ",
    mentions: [{ type: "skill", name: "pptx", index: 17 }],
  });
});

it("takes Enter as a newline, not the browser's paragraph `<div>`", async () => {
  render(<Field initial="" picks />);
  await setupUser().type(box(), "First line");
  // jsdom has no `execCommand`; a browser puts a line break at the caret.
  const lineBreak = jest.fn(() => {
    box().append("\n");
    window.getSelection()?.selectAllChildren(box());
    window.getSelection()?.collapseToEnd();
    return fireEvent.input(box());
  });
  document.execCommand = lineBreak;
  // A browser's Enter in a contentEditable asks for a paragraph.
  const enter = new InputEvent("beforeinput", {
    inputType: "insertParagraph",
    bubbles: true,
    cancelable: true,
  });
  act(() => void box().dispatchEvent(enter));
  const { user } = await openMenu("/pp");
  await user.keyboard("{Enter}");

  expect(enter.defaultPrevented).toBe(true);
  expect(lineBreak).toHaveBeenCalledWith("insertLineBreak");
  expect(box().querySelector("div")).toBeNull();
  expect(changes.at(-1)?.text).toBe("First line\n/pptx ");
});

it("warns on a skill that some users lack, in a shared prompt only", () => {
  const text = "Use /pptx and /code-review.";
  const { unmount } = render(<Field initial={text} shared />);
  expect(tileWarnings()).toEqual({
    pptx: null,
    "code-review":
      "Some people do not have this skill. For them, this text does nothing.",
  });
  unmount();

  render(<Field initial={text} />);
  expect(tileWarnings()).toEqual({ pptx: null, "code-review": null });
});

it("warns on a saved pick of a skill that the user no longer has", () => {
  render(
    <Field
      initial="Use /gone and /pptx."
      picks
      savedPicks={[
        { type: "skill", name: "gone", index: 4 },
        { type: "skill", name: "pptx", index: 14 },
      ]}
    />
  );
  expect(tileWarnings()).toEqual({ gone: MISSING, pptx: null });
});

it("keeps and warns on the tile of a skill that goes away", () => {
  const { rerender } = render(<Field initial="Use /code-review." />);
  expect(tileWarnings()).toEqual({ "code-review": null });

  mockSkills = { ...SKILLS, skills: SKILLS.skills.slice(0, 1) };
  rerender(<Field initial="Use /code-review." />);
  expect(tileWarnings()).toEqual({ "code-review": MISSING });
});

it("shows a tile on each `/name` of a pick, and reports one that text replaced", () => {
  render(
    <Field
      initial="Compare /pptx with /pptx"
      picks
      savedPicks={[{ type: "skill", name: "pptx", index: 19 }]}
    />
  );
  expect(skillTiles()).toEqual(["pptx", "pptx"]);

  // A paste of the same text over the selected tile.
  tiles()[0]?.replaceWith("/pptx");
  fireEvent.input(box());
  expect(changes.at(-1)).toEqual({
    text: "Compare /pptx with /pptx",
    mentions: [{ type: "skill", name: "pptx", index: 19 }],
  });
});

it("pastes the plain text of a rich clipboard", async () => {
  render(<Field initial="" picks />);
  await setupUser().click(box());
  const paste = fireEvent.paste(box(), {
    clipboardData: {
      getData: (type: string) =>
        type === "text/plain" ? "Team\tRegion" : "<table></table>",
    },
  });

  expect(paste).toBe(false);
  expect(changes.at(-1)?.text).toBe("Team\tRegion");
});

it("marks the placeholders that each prompt fills in, with their values", () => {
  const text =
    "{{user.name}}{{user.email}} {{user.city}} {{user.nmae}} {{CITATION_GUIDANCE}}";
  const { unmount } = render(<Field initial={text} placeholders="agent" />);
  expect(hoverPlaceholders()).toEqual([
    ["{{user.name}}", "Dana"],
    ["{{user.email}}", "dana@example.com"],
    ["{{user.city}}", "You have no value for this now. Onyx leaves it empty."],
    ["{{user.nmae}}", UNKNOWN],
    ["{{CITATION_GUIDANCE}}", GUIDANCE],
  ]);
  // Filled in for each user, but empty for the caller now: gray.
  expect(names().filter((name) => name.matches('[data-md~="empty"]'))).toEqual([
    names()[2],
  ]);
  unmount();

  // The admin system prompt fills in no user placeholder.
  const system = render(<Field initial={text} placeholders="system" />);
  expect(hoverPlaceholders().map(([, title]) => title)).toEqual([
    ...Array(4).fill(UNKNOWN),
    GUIDANCE,
  ]);
  system.unmount();

  render(<Field initial={text} />);
  expect(names()).toEqual([]);
  expect(changes).toEqual([]);
});

it("shows no value preview while the values load", () => {
  mockValues = undefined;
  render(<Field initial="Hi {{user.name}}" placeholders="agent" />);
  fireEvent.pointerOver(firstName());

  expect(screen.queryByRole("tooltip")).toBeNull();
});

it("previews the placeholder that holds the caret", () => {
  render(<Field initial="Hi {{user.name}}" placeholders="agent" />);
  act(() => {
    window.getSelection()?.collapse(firstName().firstChild, 2);
    document.dispatchEvent(new Event("selectionchange"));
  });

  const tooltip = screen.getByRole("tooltip");
  expect(tooltip).toHaveTextContent("Dana");
  expect(firstName()).toHaveAttribute("aria-describedby", tooltip.id);
});

it("previews across a line break, until an edit", () => {
  render(<Field initial="Hi {{user.name}}" placeholders="agent" />);
  // A browser line break inside the braces, as a `<br>` between marks.
  const lineBreak = document.createElement("br");
  firstName().after(lineBreak);
  expect(hoverPlaceholders()).toEqual([["{{user.name}}", "Dana"]]);
  lineBreak.remove();

  // Typing after the placeholder keeps its marks.
  box().append("!");
  fireEvent.input(box());
  expect(changes.at(-1)?.text).toBe("Hi {{user.name}}!");
  expect(box().querySelector("[data-placeholder-hover]")).toBeNull();
});

it("inserts a placeholder from the `{{` menu, as one undo step", async () => {
  render(<Field initial="" placeholders="agent" />);
  const { user, menu } = await openMenu("Hi {{{{user.na");
  expect(menu).toHaveTextContent("{{user.name}}");
  expect(menu).toHaveTextContent("Dana");

  await user.keyboard("{Enter}");
  expect(changes.at(-1)?.text).toBe("Hi {{user.name}}");
  await user.keyboard("{Control>}z{/Control}");
  expect(changes.at(-1)?.text).toBe("Hi {{user.na");
});

it("closes the placeholder menu on a token typed to its end", async () => {
  render(<Field initial="" placeholders="agent" />);
  const { user } = await openMenu("Hi {{{{user.name");
  await user.type(box(), "}}");

  expect(screen.queryByTestId("skill-picker-popover")).toBeNull();
});

it("offers the system prompt its own placeholders, and picks the hovered row", async () => {
  render(<Field initial="" placeholders="system" />);
  const { user, menu } = await openMenu("{{{{");
  expect(menu).toHaveTextContent("{{DIAGRAM_GUIDANCE}}");
  expect(menu).not.toHaveTextContent("{{user.name}}");
  expect(menu).not.toHaveTextContent("{{CITATION_GUIDANCE}}");

  const row = menu.querySelector('[data-row-index="1"]');
  if (!row) throw new Error("No second row");
  fireEvent.mouseEnter(row);
  await user.keyboard("{Enter}");
  expect(changes.at(-1)?.text).toBe("{{REMINDER_TAG_DESCRIPTION}}");
});
