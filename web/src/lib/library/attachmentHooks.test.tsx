import type { SyntheticEvent } from "react";
import { act, renderHook } from "@tests/setup/test-utils";
import { useLibraryAttachments } from "@/lib/library/attachmentHooks";
import {
  MAX_MENTIONS_PER_MESSAGE,
  type LibraryMention,
} from "@/lib/chat/types";
import type { LibraryChild } from "@/lib/library/types";
import type { PickerSections } from "@/lib/skills/picker";

const mockReport = {
  id: "file-1",
  name: "report.md",
} as unknown as LibraryChild;

const mockNone: PickerSections = { skills: [], integrations: [], library: [] };
const mockFound: PickerSections = {
  skills: [],
  integrations: [],
  library: [{ kind: "library", item: mockReport }],
};
const mockOpenItem = jest.fn();

// The entries load per query, so a null query has none.
jest.mock("@/lib/library/hooks", () => ({
  ...jest.requireActual("@/lib/library/hooks"),
  useLibraryPickerEntries: (query: string | null) =>
    query === null ? mockNone : mockFound,
  useOpenLibraryItem: () => mockOpenItem,
}));

let input: HTMLTextAreaElement;
beforeEach(() => {
  input = document.createElement("textarea");
  document.body.appendChild(input);
  input.focus();
});
afterEach(() => input.remove());

function type(
  attachments: { current: ReturnType<typeof useLibraryAttachments> },
  value: string
) {
  input.value = value;
  input.setSelectionRange(value.length, value.length);
  act(() =>
    attachments.current.picker.onInput({
      currentTarget: input,
      nativeEvent: new Event("input"),
    } as unknown as SyntheticEvent<HTMLElement>)
  );
}

test("a late file of a link stays within the limit of distinct mentions", () => {
  const files = Array.from(
    { length: MAX_MENTIONS_PER_MESSAGE },
    (_, index): LibraryMention => ({
      type: "library_file",
      artifact_id: `f-${index}`,
      name: `${index}.md`,
    })
  );
  const { result } = renderHook(() =>
    useLibraryAttachments({
      message: "x",
      mentions: [{ type: "skill", name: "triage" }],
      deleteToken: () => true,
    })
  );
  act(() => result.current.attach(files));
  expect(result.current.attached).toHaveLength(MAX_MENTIONS_PER_MESSAGE - 1);
});

test("a fresh @ opens the menu after Esc dismissed one at the same place", () => {
  const { result } = renderHook(() =>
    useLibraryAttachments({
      message: "x",
      mentions: [],
      deleteToken: () => true,
    })
  );
  type(result, "@rep");
  expect(result.current.picker.open).toBe(true);
  act(() => result.current.picker.onEscape());
  expect(result.current.picker.open).toBe(false);

  type(result, "");
  type(result, "@");
  expect(result.current.picker.open).toBe(true);
});
