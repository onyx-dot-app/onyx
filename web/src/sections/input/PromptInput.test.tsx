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

function skillTiles() {
  return Array.from(
    screen.getByRole("textbox").querySelectorAll('[data-mention-type="skill"]'),
    (tile) => tile.textContent
  );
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
  mockValues = { name: "Dana" };
});

it("shows the skills that saved instructions name as tiles", () => {
  render(<Field initial="Use /pptx, not /unknown or a/code-review." />);

  expect(skillTiles()).toEqual(["pptx"]);
  expect(screen.getByRole("textbox")).toHaveTextContent(
    "Use pptx, not /unknown or a/code-review."
  );
  expect(changes).toEqual([]);
});

it("puts a skill picked from the `/` menu in the text as `/name`", async () => {
  const user = setupUser();
  render(<Field initial="" picks />);

  await user.type(screen.getByRole("textbox"), "Make a deck with /pp");
  expect(await screen.findByTestId("skill-picker-popover")).toHaveTextContent(
    "/pptx"
  );
  await user.keyboard("{Enter}");

  expect(skillTiles()).toEqual(["pptx"]);
  expect(changes.at(-1)).toEqual({
    text: "Make a deck with /pptx ",
    mentions: [{ type: "skill", name: "pptx", index: 17 }],
  });
});

it("leaves the focus where it is when it mounts", () => {
  render(<Field initial="Use /pptx." />);

  expect(screen.getByRole("textbox")).not.toHaveFocus();
});

it("takes Enter as a newline, not the browser's paragraph `<div>`", async () => {
  const user = setupUser();
  render(<Field initial="" picks />);
  const input = screen.getByRole("textbox");
  await user.type(input, "First line");

  // A browser's Enter in a contentEditable asks for a paragraph.
  const enter = new InputEvent("beforeinput", {
    inputType: "insertParagraph",
    bubbles: true,
    cancelable: true,
  });
  act(() => {
    input.dispatchEvent(enter);
  });
  await user.type(input, "/pp");
  expect(await screen.findByTestId("skill-picker-popover")).toHaveTextContent(
    "/pptx"
  );
  await user.keyboard("{Enter}");

  expect(enter.defaultPrevented).toBe(true);
  expect(input.querySelector("div")).toBeNull();
  expect(changes.at(-1)?.text).toBe("First line\n/pptx ");
});

function tileWarnings() {
  return Object.fromEntries(
    Array.from(
      screen
        .getByRole("textbox")
        .querySelectorAll('[data-mention-type="skill"]'),
      (tile) => [
        tile.textContent,
        tile.classList.contains("bg-status-warning-01")
          ? tile.getAttribute("aria-description")
          : null,
      ]
    )
  );
}

it("warns on a skill that some users lack, in a shared prompt only", () => {
  const { unmount } = render(
    <Field initial="Use /pptx and /code-review." shared />
  );

  expect(tileWarnings()).toEqual({
    pptx: null,
    "code-review":
      "Some people do not have this skill. For them, this text does nothing.",
  });

  unmount();
  render(<Field initial="Use /pptx and /code-review." />);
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

  expect(tileWarnings()).toEqual({
    gone: "You do not have this skill. Remove it, or ask an admin for access.",
    pptx: null,
  });
});

it("reports a tile that identical plain text replaced", () => {
  render(
    <Field
      initial="Use /pptx now"
      picks
      savedPicks={[{ type: "skill", name: "pptx", index: 4 }]}
    />
  );
  const input = screen.getByRole("textbox");
  const tile = input.querySelector('[data-mention-type="skill"]');
  if (!tile) throw new Error("No tile");

  // A paste of the same text over the selected tile.
  tile.replaceWith(document.createTextNode("/pptx"));
  fireEvent.input(input);

  expect(changes.at(-1)).toEqual({ text: "Use /pptx now", mentions: [] });
});

it("shows a tile on each `/name` of a saved pick", () => {
  render(
    <Field
      initial="Compare /pptx with /pptx"
      picks
      savedPicks={[{ type: "skill", name: "pptx", index: 19 }]}
    />
  );

  expect(skillTiles()).toEqual(["pptx", "pptx"]);
});

it("pastes the plain text of a rich clipboard", async () => {
  const user = setupUser();
  render(<Field initial="" picks />);
  const input = screen.getByRole("textbox");
  await user.click(input);

  const paste = fireEvent.paste(input, {
    clipboardData: {
      getData: (type: string) =>
        type === "text/plain"
          ? "Team\tRegion"
          : "<table><tr><td>Team</td><td>Region</td></tr></table>",
    },
  });

  expect(paste).toBe(false);
  expect(changes.at(-1)?.text).toBe("Team\tRegion");
});

it("keeps the tile of a skill that the user no longer has", () => {
  const { rerender } = render(<Field initial="Use /code-review." />);
  expect(skillTiles()).toEqual(["code-review"]);

  mockSkills = { ...SKILLS, skills: SKILLS.skills.slice(0, 1) };
  rerender(<Field initial="Use /code-review." />);

  expect(skillTiles()).toEqual(["code-review"]);
  expect(
    screen
      .getByRole("textbox")
      .querySelector('[data-mention-type="skill"]')
      ?.getAttribute("aria-description")
  ).toBe("You do not have this skill. Remove it, or ask an admin for access.");
});

let mockValues: Record<string, string> | undefined = { name: "Dana" };
jest.mock("@/lib/agents/hooks", () => ({
  usePlaceholderValues: (enabled: boolean) =>
    enabled ? mockValues : undefined,
}));

/** Each placeholder token, and the tooltip a hover over its name shows. */
function hoverPlaceholders() {
  const input = screen.getByRole("textbox");
  const names = Array.from(
    input.querySelectorAll<HTMLElement>(
      '[data-md~="placeholder"]:not([data-md~="edge"])'
    )
  );
  return names.map((name) => {
    fireEvent.pointerOver(name);
    const token = Array.from(
      input.querySelectorAll("[data-placeholder-hover]"),
      (mark) => mark.textContent
    ).join("");
    return [token, screen.getByRole("tooltip").textContent];
  });
}

const UNKNOWN = "Invalid placeholder. It stays as text.";

it("marks the placeholders that each prompt fills in, with their values", () => {
  const text =
    "Hi {{user.name}}, {{user.city}}, {{user.nmae}} at {{CITATION_GUIDANCE}}.";
  const { unmount } = render(<Field initial={text} placeholders="agent" />);
  expect(hoverPlaceholders()).toEqual([
    ["{{user.name}}", "Dana"],
    ["{{user.city}}", "You have no value for this now. Onyx leaves it empty."],
    ["{{user.nmae}}", UNKNOWN],
    ["{{CITATION_GUIDANCE}}", "Onyx puts its own guidance here."],
  ]);
  // Filled in for each user, but empty for the caller now: gray.
  expect(
    screen
      .getByRole("textbox")
      .querySelector('[data-md~="empty"]:not([data-md~="edge"])')
  ).toHaveTextContent("user.city");
  unmount();

  // The admin system prompt fills in no user placeholder.
  const system = render(<Field initial={text} placeholders="system" />);
  expect(hoverPlaceholders().map(([, title]) => title)).toEqual([
    UNKNOWN,
    UNKNOWN,
    UNKNOWN,
    "Onyx puts its own guidance here.",
  ]);
  system.unmount();

  render(<Field initial={text} />);
  expect(hoverPlaceholders()).toEqual([]);
  expect(changes).toEqual([]);
});

it("previews each of two placeholders side by side", () => {
  mockValues = { name: "Dana", email: "dana@example.com" };
  render(<Field initial="{{user.name}}{{user.email}}" placeholders="agent" />);

  expect(hoverPlaceholders()).toEqual([
    ["{{user.name}}", "Dana"],
    ["{{user.email}}", "dana@example.com"],
  ]);
  mockValues = { name: "Dana" };
});

it("shows no value preview while the values load", () => {
  mockValues = undefined;
  render(<Field initial="Hi {{user.name}}" placeholders="agent" />);
  const name = screen
    .getByRole("textbox")
    .querySelector<HTMLElement>(
      '[data-md~="placeholder"]:not([data-md~="edge"])'
    );
  if (!name) throw new Error("No placeholder");

  fireEvent.pointerOver(name);

  expect(screen.queryByRole("tooltip")).toBeNull();
  mockValues = { name: "Dana" };
});

it("previews the placeholder that holds the caret", () => {
  render(<Field initial="Hi {{user.name}}" placeholders="agent" />);
  const name = screen
    .getByRole("textbox")
    .querySelector<HTMLElement>(
      '[data-md~="placeholder"]:not([data-md~="edge"])'
    );
  const text = name?.firstChild;
  if (!name || !text) throw new Error("No placeholder");

  act(() => {
    window.getSelection()?.collapse(text, 2);
    document.dispatchEvent(new Event("selectionchange"));
  });

  const tooltip = screen.getByRole("tooltip");
  expect(tooltip).toHaveTextContent("Dana");
  expect(name).toHaveAttribute("aria-describedby", tooltip.id);
});

it("clears the hover background when an edit keeps the placeholder", () => {
  render(<Field initial="Hi {{user.name}}" placeholders="agent" />);
  const input = screen.getByRole("textbox");
  const name = input.querySelector<HTMLElement>(
    '[data-md~="placeholder"]:not([data-md~="edge"])'
  );
  if (!name) throw new Error("No placeholder");
  fireEvent.pointerOver(name);
  expect(name).toHaveAttribute("data-placeholder-hover");

  // Typing after the placeholder keeps its marks.
  input.append("!");
  fireEvent.input(input);

  expect(changes.at(-1)?.text).toBe("Hi {{user.name}}!");
  expect(input.querySelector("[data-placeholder-hover]")).toBeNull();
});

it("offers the placeholders that the prompt fills in after `{{`", async () => {
  const user = setupUser();
  render(<Field initial="" placeholders="agent" />);

  // `{{` types one literal `{` in user-event.
  await user.type(screen.getByRole("textbox"), "Hi {{{{user.na");
  const menu = await screen.findByTestId("skill-picker-popover");
  expect(menu).toHaveTextContent("{{user.name}}");
  expect(menu).toHaveTextContent("Dana");
  await user.keyboard("{Enter}");

  expect(changes.at(-1)?.text).toBe("Hi {{user.name}}");
});

it("offers only the system placeholders in the system prompt", async () => {
  const user = setupUser();
  render(<Field initial="" placeholders="system" />);

  await user.type(screen.getByRole("textbox"), "{{{{");
  const menu = await screen.findByTestId("skill-picker-popover");

  expect(menu).toHaveTextContent("{{DIAGRAM_GUIDANCE}}");
  expect(menu).not.toHaveTextContent("{{user.name}}");
});

it("previews a placeholder whose braces hold a line break", () => {
  render(<Field initial="Hi {{user.name}}" placeholders="agent" />);
  const input = screen.getByRole("textbox");
  const name = input.querySelector<HTMLElement>(
    '[data-md~="placeholder"]:not([data-md~="edge"])'
  );
  if (!name) throw new Error("No placeholder");
  // A browser line break inside the braces, as a `<br>` between marks.
  name.after(document.createElement("br"));

  fireEvent.pointerOver(name);

  expect(screen.getByRole("tooltip")).toHaveTextContent("Dana");
});

it("closes the placeholder menu on a token typed to its end", async () => {
  const user = setupUser();
  render(<Field initial="" placeholders="agent" />);
  const input = screen.getByRole("textbox");

  await user.type(input, "Hi {{{{user.name");
  expect(await screen.findByTestId("skill-picker-popover")).toBeVisible();
  await user.type(input, "}}");

  expect(screen.queryByTestId("skill-picker-popover")).toBeNull();
});

it("leaves the citation placeholder out of the menu", async () => {
  const user = setupUser();
  render(<Field initial="" placeholders="system" />);

  await user.type(screen.getByRole("textbox"), "{{{{");

  expect(
    await screen.findByTestId("skill-picker-popover")
  ).not.toHaveTextContent("{{CITATION_GUIDANCE}}");
});

it("undoes a placeholder pick in one step", async () => {
  const user = setupUser();
  render(<Field initial="" placeholders="agent" />);
  const input = screen.getByRole("textbox");
  await user.type(input, "Hi {{{{user.na");
  await screen.findByTestId("skill-picker-popover");
  await user.keyboard("{Enter}");
  expect(changes.at(-1)?.text).toBe("Hi {{user.name}}");

  await user.keyboard("{Control>}z{/Control}");

  expect(changes.at(-1)?.text).toBe("Hi {{user.na");
});

it("picks the placeholder row under the pointer", async () => {
  const user = setupUser();
  render(<Field initial="" placeholders="system" />);
  await user.type(screen.getByRole("textbox"), "{{{{");
  const menu = await screen.findByTestId("skill-picker-popover");
  const row = menu.querySelector('[data-row-index="1"]');
  if (!row) throw new Error("No second row");

  fireEvent.mouseEnter(row);
  await user.keyboard("{Enter}");

  expect(changes.at(-1)?.text).toBe("{{REMINDER_TAG_DESCRIPTION}}");
});
