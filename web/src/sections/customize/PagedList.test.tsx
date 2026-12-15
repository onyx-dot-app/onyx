import { useState } from "react";
import { render, screen, setupUser } from "@tests/setup/test-utils";
import PagedList from "@/sections/customize/PagedList";

function names(count: number): string[] {
  return Array.from({ length: count }, (_, index) => `plugin-${index + 1}`);
}

function List({ items, search }: { items: string[]; search?: string }) {
  return (
    <PagedList items={items} resetKey={search}>
      {(shown) => (
        <ul>
          {shown.map((name) => (
            <li key={name}>{name}</li>
          ))}
        </ul>
      )}
    </PagedList>
  );
}

function shownNames(): (string | null)[] {
  return screen.getAllByRole("listitem").map((item) => item.textContent);
}

test("a list that fits one page shows every item and no page controls", () => {
  render(<List items={names(10)} />);

  expect(shownNames()).toEqual(names(10));
  expect(
    screen.queryByRole("button", { name: "Next page" })
  ).not.toBeInTheDocument();
});

test("a longer list shows ten items and the next page shows the rest", async () => {
  const user = setupUser();
  render(<List items={names(13)} />);

  expect(shownNames()).toEqual(names(10));
  await user.click(screen.getByRole("button", { name: "Next page" }));
  expect(shownNames()).toEqual(["plugin-11", "plugin-12", "plugin-13"]);
});

test("a list that shrinks under the shown page falls back to its last page", async () => {
  const user = setupUser();
  const { rerender } = render(<List items={names(25)} />);
  await user.click(screen.getByRole("button", { name: "Next page" }));
  await user.click(screen.getByRole("button", { name: "Next page" }));
  expect(shownNames()).toEqual(names(25).slice(20));

  rerender(<List items={names(12)} />);

  expect(shownNames()).toEqual(["plugin-11", "plugin-12"]);
});

test("a caller that keeps the page gets the list back on it", async () => {
  const user = setupUser();
  function Kept({ open }: { open: boolean }) {
    const [page, setPage] = useState(1);
    return open ? (
      <PagedList items={names(25)} page={page} onPageChange={setPage}>
        {(shown) => (
          <ul>
            {shown.map((name) => (
              <li key={name}>{name}</li>
            ))}
          </ul>
        )}
      </PagedList>
    ) : null;
  }
  const { rerender } = render(<Kept open />);
  await user.click(screen.getByRole("button", { name: "Next page" }));
  expect(shownNames()).toEqual(names(25).slice(10, 20));

  rerender(<Kept open={false} />);
  rerender(<Kept open />);

  expect(shownNames()).toEqual(names(25).slice(10, 20));
});

test("a new search goes back to the first page", async () => {
  const user = setupUser();
  const { rerender } = render(<List items={names(25)} search="kit" />);
  await user.click(screen.getByRole("button", { name: "Next page" }));
  expect(shownNames()).toEqual(names(25).slice(10, 20));

  rerender(<List items={names(25)} search="kits" />);
  expect(shownNames()).toEqual(names(10));

  // The first search text again does not bring its page back.
  rerender(<List items={names(25)} search="kit" />);
  expect(shownNames()).toEqual(names(10));
});
