import { useState, type SyntheticEvent } from "react";
import useSWR, { SWRConfig } from "swr";
import {
  act,
  render,
  renderHook,
  screen,
  setupUser,
  waitFor,
} from "@tests/setup/test-utils";
import { customFixture } from "@/lib/skills/__fixtures__/picker";
import { useEntryPicker, usePluginBulkSelection } from "@/lib/skills/hooks";
import type { PickerSections } from "@/lib/skills/picker";
import type { CustomSkill, SkillsList } from "@/lib/skills/types";
import { SWR_KEYS } from "@/lib/swr-keys";
import { toast } from "@opal/layouts";

const mockBulkUpdateSkills = jest.fn();
jest.mock("@/lib/skills/api", () => ({
  ...jest.requireActual("@/lib/skills/api"),
  bulkUpdateSkills: (...args: unknown[]) => mockBulkUpdateSkills(...args),
}));
jest.mock("@/lib/skills/cache", () => ({
  refreshSkillListsChecked: () => Promise.resolve(true),
}));

const toggling = customFixture({ id: "toggling", name: "toggling" });
const target = customFixture({ id: "target", name: "target" });

function Harness({ items }: { items: CustomSkill[] }) {
  const bulk = usePluginBulkSelection({
    items,
    noun: "plugin",
    enablement: {
      isPending: (id) => id === toggling.id,
      enabledOf: (skill) => skill.enabled,
    },
  });
  return (
    <>
      <button onClick={() => bulk.select(new Set([toggling.id]))}>
        select toggling
      </button>
      <button onClick={() => bulk.confirmDelete([target])}>
        delete target
      </button>
      <button onClick={() => void bulk.run("delete")}>run delete</button>
      <button onClick={() => void bulk.run("share", {})}>run share</button>
      <button onClick={() => bulk.select(new Set([target.id]))}>
        select target
      </button>
      <p data-testid="delete-open">{String(bulk.deleteModal.isOpen)}</p>
      <p data-testid="selection">{[...bulk.selectedIds].join(",")}</p>
      <p data-testid="busy">{String(bulk.busy)}</p>
    </>
  );
}

async function deleteTarget(user: ReturnType<typeof setupUser>) {
  await user.click(screen.getByRole("button", { name: "delete target" }));
  await user.click(screen.getByRole("button", { name: "run delete" }));
}

test("a pending toggle of a selected plugin does not block deleting another", async () => {
  mockBulkUpdateSkills.mockResolvedValue({
    succeeded: [target.id],
    failed: [],
  });
  const user = setupUser();
  render(<Harness items={[toggling, target]} />);

  await user.click(screen.getByRole("button", { name: "select toggling" }));
  await deleteTarget(user);

  await waitFor(() =>
    expect(mockBulkUpdateSkills).toHaveBeenCalledWith({
      action: "delete",
      skill_ids: [target.id],
    })
  );
});

test("a finished share keeps a delete confirmation open", async () => {
  let finish: (value: unknown) => void = () => undefined;
  mockBulkUpdateSkills.mockReturnValue(
    new Promise((resolve) => {
      finish = resolve;
    })
  );
  const user = setupUser();
  render(<Harness items={[toggling, target]} />);

  await user.click(screen.getByRole("button", { name: "select target" }));
  await user.click(screen.getByRole("button", { name: "run share" }));
  await user.click(screen.getByRole("button", { name: "delete target" }));
  finish({ succeeded: [target.id], failed: [] });

  await waitFor(() =>
    expect(screen.getByTestId("busy")).toHaveTextContent("false")
  );
  expect(screen.getByTestId("delete-open")).toHaveTextContent("true");
});

test("a row delete keeps the selection of other plugins", async () => {
  mockBulkUpdateSkills.mockResolvedValue({
    succeeded: [target.id],
    failed: [],
  });
  const user = setupUser();
  render(<Harness items={[toggling, target]} />);

  await user.click(screen.getByRole("button", { name: "select toggling" }));
  await deleteTarget(user);

  await waitFor(() => expect(mockBulkUpdateSkills).toHaveBeenCalled());
  await waitFor(() =>
    expect(screen.getByTestId("busy")).toHaveTextContent("false")
  );
  expect(screen.getByTestId("selection")).toHaveTextContent(toggling.id);
});

test("a finished delete says the plugins were deleted", async () => {
  mockBulkUpdateSkills.mockResolvedValue({
    succeeded: [target.id],
    failed: [],
  });
  const success = jest.spyOn(toast, "success");
  const user = setupUser();
  render(<Harness items={[toggling, target]} />);
  await deleteTarget(user);
  await waitFor(() => expect(success).toHaveBeenCalledWith("1 plugin deleted"));
  success.mockRestore();
});

test("a failed delete shows an error toast", async () => {
  mockBulkUpdateSkills.mockResolvedValue({
    succeeded: [],
    failed: [{ skill_id: target.id, detail: "In use" }],
  });
  const error = jest.spyOn(toast, "error");
  const user = setupUser();
  render(<Harness items={[toggling, target]} />);

  await deleteTarget(user);

  await waitFor(() =>
    expect(error).toHaveBeenCalledWith("1 plugin could not be deleted")
  );
  error.mockRestore();
});

test("a failed delete of a plugin gone from the list leaves no selection", async () => {
  mockBulkUpdateSkills.mockResolvedValue({
    succeeded: [],
    failed: [{ skill_id: target.id, detail: "Skill not found" }],
  });
  const user = setupUser();
  const { rerender } = render(<Harness items={[toggling, target]} />);

  await user.click(screen.getByRole("button", { name: "select target" }));
  await deleteTarget(user);
  await waitFor(() =>
    expect(screen.getByTestId("busy")).toHaveTextContent("false")
  );
  rerender(<Harness items={[toggling]} />);

  expect(screen.getByTestId("selection")).toBeEmptyDOMElement();
});

function CachedNames() {
  const { data } = useSWR<SkillsList>(SWR_KEYS.userSkills, null);
  return (
    <p data-testid="cached">
      {(data?.customs ?? []).map((skill) => skill.name).join(",")}
    </p>
  );
}

test("a delete drops the deleted plugin from the cached list", async () => {
  mockBulkUpdateSkills.mockResolvedValue({
    succeeded: [target.id],
    failed: [],
  });
  const list: SkillsList = {
    builtins: [],
    customs: [toggling, target],
    publish_action: "publish",
  };
  const user = setupUser();
  render(
    <SWRConfig
      value={{
        provider: () => new Map([[SWR_KEYS.userSkills, { data: list }]]),
      }}
    >
      <Harness items={[toggling, target]} />
      <CachedNames />
    </SWRConfig>
  );
  expect(screen.getByTestId("cached")).toHaveTextContent("toggling,target");

  await deleteTarget(user);

  await waitFor(() =>
    expect(screen.getByTestId("cached")).toHaveTextContent(/^toggling$/)
  );
});

describe("useEntryPicker", () => {
  const SKILLS: PickerSections = {
    skills: [
      { kind: "skill", name: "launch plan", description: "", path: "" },
      { kind: "skill", name: "pdf", description: "", path: "" },
    ],
    integrations: [],
  };
  const NONE: PickerSections = { skills: [], integrations: [] };
  const byName = (entries: PickerSections, query: string): PickerSections => ({
    skills: entries.skills.filter((skill) => skill.name.startsWith(query)),
    integrations: [],
  });

  let input: HTMLTextAreaElement;
  beforeEach(() => {
    input = document.createElement("textarea");
    document.body.appendChild(input);
    input.focus();
  });
  afterEach(() => input.remove());

  /** Types `value` with the caret at its end, as an input event does. */
  function type(
    picker: {
      current: { onInput: (event: SyntheticEvent<HTMLElement>) => void };
    },
    value: string
  ) {
    input.value = value;
    input.setSelectionRange(value.length, value.length);
    act(() =>
      picker.current.onInput({
        currentTarget: input,
        nativeEvent: new Event("input"),
      } as unknown as SyntheticEvent<HTMLElement>)
    );
  }

  test("onQueryChange reports the query with no entries, and null without a trigger", () => {
    const onQueryChange = jest.fn();
    const { result } = renderHook(() =>
      useEntryPicker({
        trigger: "@",
        entries: NONE,
        filter: byName,
        onSelect: jest.fn(),
        onQueryChange,
      })
    );
    type(result, "read @la");
    type(result, "read @la");
    type(result, "read @la x");
    expect(onQueryChange.mock.calls).toEqual([["la"], [null]]);
    expect(result.current.open).toBe(false);
  });

  test("onQueryChange reports null when the session ends by a caret move, Esc or a pick", () => {
    const onQueryChange = jest.fn();
    const { result } = renderHook(() =>
      useEntryPicker({
        trigger: "@",
        entries: SKILLS,
        filter: byName,
        onSelect: jest.fn(),
        onQueryChange,
      })
    );
    type(result, "@la");
    input.setSelectionRange(0, 0);
    act(() => {
      document.dispatchEvent(new Event("selectionchange"));
    });
    expect(result.current.open).toBe(false);
    expect(onQueryChange.mock.calls).toEqual([["la"], [null]]);

    type(result, "@la");
    act(() => result.current.onEscape());
    expect(onQueryChange.mock.calls.slice(2)).toEqual([["la"], [null]]);
    // The dismissed trigger keeps its query unreported.
    type(result, "@lau");
    expect(result.current.open).toBe(false);
    expect(onQueryChange).toHaveBeenCalledTimes(4);

    type(result, "x @p");
    expect(result.current.open).toBe(true);
    act(() => result.current.onSelect(SKILLS.skills[1]!));
    expect(onQueryChange.mock.calls.slice(4)).toEqual([["p"], [null]]);
  });

  test("a fresh trigger after Esc reports its query when Esc cleared the entries", () => {
    const onQueryChange = jest.fn();
    // The host loads its entries per query, so a null query clears them.
    const { result } = renderHook(() => {
      const [query, setQuery] = useState<string | null>(null);
      return useEntryPicker({
        trigger: "@",
        entries: query === null ? NONE : SKILLS,
        filter: byName,
        onSelect: jest.fn(),
        onQueryChange: (next) => {
          onQueryChange(next);
          setQuery(next);
        },
      });
    });
    type(result, "@la");
    expect(result.current.open).toBe(true);
    act(() => result.current.onEscape());
    type(result, "");
    type(result, "@");
    expect(onQueryChange).toHaveBeenLastCalledWith("");
  });

  test("spaces lets the query hold a space", () => {
    const onQueryChange = jest.fn();
    const { result } = renderHook(() =>
      useEntryPicker({
        trigger: "@",
        entries: SKILLS,
        filter: byName,
        onSelect: jest.fn(),
        spaces: true,
        onQueryChange,
      })
    );
    type(result, "@launch p");
    expect(result.current.open).toBe(true);
    expect(result.current.query).toBe("launch p");
    expect(onQueryChange).toHaveBeenLastCalledWith("launch p");
  });

  test("the menu keeps its anchor while the query grows", () => {
    const { result } = renderHook(() =>
      useEntryPicker({
        trigger: "/",
        entries: SKILLS,
        filter: byName,
        onSelect: jest.fn(),
      })
    );
    type(result, "/p");
    const anchor = result.current.anchorRect;
    expect(anchor).not.toBeNull();
    type(result, "/pd");
    expect(result.current.open).toBe(true);
    expect(result.current.anchorRect).toBe(anchor);
  });

  test("the menu keeps its anchor when its trigger's session closes and opens again", () => {
    const { result } = renderHook(() =>
      useEntryPicker({
        trigger: "/",
        entries: SKILLS,
        filter: byName,
        onSelect: jest.fn(),
      })
    );
    type(result, "/p");
    const anchor = result.current.anchorRect;
    type(result, "/p ");
    expect(result.current.open).toBe(false);
    type(result, "/p");
    expect(result.current.open).toBe(true);
    expect(result.current.anchorRect).toBe(anchor);
  });

  test("the menu keeps its anchor when a query that matched nothing matches again", () => {
    const { result } = renderHook(() =>
      useEntryPicker({
        trigger: "/",
        entries: SKILLS,
        filter: byName,
        onSelect: jest.fn(),
      })
    );
    type(result, "/p");
    const anchor = result.current.anchorRect;
    type(result, "/pdfx");
    expect(result.current.open).toBe(false);
    type(result, "/pdf");
    expect(result.current.open).toBe(true);
    expect(result.current.anchorRect).toBe(anchor);
  });

  test("a query opens again when its results replace the entries that a load cleared", () => {
    const { result, rerender } = renderHook(
      ({ entries }) =>
        useEntryPicker({
          trigger: "@",
          entries,
          filter: byName,
          onSelect: jest.fn(),
          onQueryChange: jest.fn(),
        }),
      { initialProps: { entries: SKILLS } }
    );
    type(result, "@p");
    type(result, "@pd");
    rerender({ entries: NONE });
    expect(result.current.open).toBe(false);
    rerender({ entries: { ...SKILLS } });
    expect(result.current.open).toBe(true);
    expect(result.current.query).toBe("pd");
  });

  test("onQueryChange reports null when a pending match is given up", () => {
    const onQueryChange = jest.fn();
    const { result, rerender } = renderHook(
      ({ entries }) =>
        useEntryPicker({
          trigger: "@",
          entries,
          filter: byName,
          onSelect: jest.fn(),
          onQueryChange,
        }),
      { initialProps: { entries: NONE } }
    );
    type(result, "@la");
    act(() => input.blur());
    expect(onQueryChange.mock.calls).toEqual([["la"], [null]]);

    input.focus();
    type(result, "@la");
    // The caret moved, but its `selectionchange` has not come yet.
    input.setSelectionRange(0, 0);
    rerender({ entries: SKILLS });
    expect(result.current.open).toBe(false);
    expect(onQueryChange.mock.calls.slice(2)).toEqual([["la"], [null]]);
  });
});
