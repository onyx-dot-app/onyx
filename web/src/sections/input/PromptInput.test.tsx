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
}: {
  initial: string;
  /** Pass picks, as a form that saves them does. */
  picks?: boolean;
  savedPicks?: PlacedMention[];
  shared?: boolean;
}) {
  const [value, setValue] = useState(initial);
  const [mentions, setMentions] = useState<PlacedMention[]>(savedPicks);
  return (
    <PromptInput
      value={value}
      shared={shared}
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
/** Types `text`, and returns the menu it opens. */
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
