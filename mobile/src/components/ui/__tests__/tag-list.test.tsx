import { describe, expect, it, jest } from "@jest/globals";
import { fireEvent, render, screen } from "@testing-library/react-native";
import { PortalHost } from "@rn-primitives/portal";

import { Text } from "@/components/ui/text";
import { Tag } from "@/components/ui/tag";
import { TagList, type TagListItem } from "@/components/ui/tag-list";
import { pressPopoverTrigger } from "@/components/ui/__tests__/popoverTesting";
import SvgPlug from "@/icons/plug";

jest.mock("react-native-safe-area-context", () => ({
  useSafeAreaInsets: () => ({ top: 0, bottom: 0, left: 0, right: 0 }),
}));

function renderList(items: TagListItem[], maxVisible?: number) {
  return render(
    <>
      <TagList items={items} maxVisible={maxVisible} />
      <PortalHost />
    </>,
  );
}

const items: TagListItem[] = ["alpha", "beta", "gamma", "delta"].map(
  (label) => ({
    id: label,
    label,
    details: <Text>{`About ${label}`}</Text>,
  }),
);

describe("TagList", () => {
  it("shows every item when no maximum is set", () => {
    renderList(items);
    for (const item of items)
      expect(screen.getByLabelText(item.label)).toBeTruthy();
    expect(screen.queryByText(/^\+/)).toBeNull();
  });

  it("opens an item's details on tap", () => {
    renderList(items);
    expect(screen.queryByText("About alpha")).toBeNull();

    pressPopoverTrigger(screen.getByLabelText("alpha"));

    expect(screen.getByText("About alpha")).toBeTruthy();
  });

  it("shows the items past the maximum after a tap on the +N tag", () => {
    renderList(items, 2);
    expect(screen.queryByLabelText("gamma")).toBeNull();

    fireEvent.press(screen.getByLabelText("Show 2 more: gamma, delta"));

    expect(screen.queryByText("+2")).toBeNull();
    // A tag that the +N tag held keeps its details.
    pressPopoverTrigger(screen.getByLabelText("delta"));
    expect(screen.getByText("About delta")).toBeTruthy();
  });

  it("opens the full title of a capped tag with no details", () => {
    renderList([{ id: "a", label: "A long integration name", icon: SvgPlug }]);

    pressPopoverTrigger(screen.getByLabelText("A long integration name"));

    expect(screen.getAllByText("A long integration name")).toHaveLength(2);
  });

  it("gives each tag a touch target of 44pt", () => {
    renderList([items[0], { id: "b", label: "beta" }]);
    for (const label of ["alpha", "beta"]) {
      const { top, bottom } = screen.getByLabelText(label).props.hitSlop;
      expect(24 + top + bottom).toBe(44);
    }
  });
});

describe("Tag", () => {
  it("opens its tooltip on tap", () => {
    render(
      <>
        <Tag title="alpha" tooltip="The first letter" />
        <PortalHost />
      </>,
    );

    pressPopoverTrigger(screen.getByLabelText("alpha"));

    expect(screen.getByText("The first letter")).toBeTruthy();
  });

  it("stays static with no tooltip and no cap", () => {
    render(<Tag title="alpha" />);
    expect(screen.queryByRole("button")).toBeNull();
  });
});
