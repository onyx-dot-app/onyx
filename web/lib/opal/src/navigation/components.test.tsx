import { createContext, memo, useContext, useEffect, useMemo } from "react";
import { act, render, screen } from "@testing-library/react";
import {
  CurrentUrl,
  NavigationProvider,
  useNavigation,
  usePathname,
  useQuery,
} from "@opal/navigation";

// Next's hooks as they are: each reads a context that changes on a navigation,
// so each renders its caller then.
const mockNextUrl = createContext("/app");
const mockRouter = {
  push: jest.fn(),
  replace: jest.fn(),
  refresh: jest.fn(),
  prefetch: jest.fn(),
};
jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  usePathname: () => useContext(mockNextUrl).split("?")[0],
  useSearchParams: () => {
    const url = useContext(mockNextUrl);
    return useMemo(() => new URLSearchParams(url.split("?")[1]), [url]);
  },
  useRouter: () => {
    const url = useContext(mockNextUrl);
    return useMemo(() => ({ ...mockRouter, bfcacheId: url }), [url]);
  },
}));

const CHATS = ["a", "b", "c", "d", "e"];
const renders: string[] = [];

const Row = memo(function Row({ id }: { id: string }) {
  renders.push(id);
  const navigation = useNavigation();
  const current = `${usePathname()}?${useQuery()}` === `/app?chatId=${id}`;
  return (
    <a
      {...navigation.linkTo(`/app?chatId=${id}`)}
      aria-current={current ? "page" : undefined}
    >
      {id}
    </a>
  );
});

function List() {
  const query = useQuery();
  return CHATS.map((id) => (
    <CurrentUrl key={id} current={query === `chatId=${id}`}>
      <Row id={id} />
    </CurrentUrl>
  ));
}

const list = <List />;

/** The app with Next's URL at `url`. */
function app(url: string) {
  return (
    <mockNextUrl.Provider value={url}>
      <NavigationProvider>{list}</NavigationProvider>
    </mockNextUrl.Provider>
  );
}

function currentRows(): string[] {
  return screen
    .getAllByRole("link")
    .filter((link) => link.getAttribute("aria-current") === "page")
    .map((link) => link.textContent ?? "");
}

function renderAt(url: string) {
  window.history.replaceState(null, "", url);
  const view = render(app(url));
  renders.length = 0;
  return view;
}

test("a click renders the old and the new current row, and Next's commit no row", () => {
  const { rerender } = renderAt("/app?chatId=a");

  act(() => screen.getByRole("link", { name: "c" }).click());
  expect(currentRows()).toEqual(["c"]);
  expect([...new Set(renders)].sort()).toEqual(["a", "c"]);

  renders.length = 0;
  rerender(app("/app?chatId=c"));
  expect(currentRows()).toEqual(["c"]);
  expect(renders).toEqual([]);
});

test("a URL that Next chose, as for a redirect, moves the current row", () => {
  const { rerender } = renderAt("/app?chatId=a");

  window.history.replaceState(null, "", "/app?chatId=d");
  rerender(app("/app?chatId=d"));

  expect(currentRows()).toEqual(["d"]);
  expect([...new Set(renders)].sort()).toEqual(["a", "d"]);
});

test("Back shows the earlier row before Next does", () => {
  const { rerender } = renderAt("/app?chatId=a");
  act(() => screen.getByRole("link", { name: "b" }).click());
  rerender(app("/app?chatId=b"));

  act(() => {
    window.history.replaceState(null, "", "/app?chatId=a");
    window.dispatchEvent(new PopStateEvent("popstate"));
  });
  expect(currentRows()).toEqual(["a"]);

  rerender(app("/app?chatId=a"));
  expect(currentRows()).toEqual(["a"]);
});

test("a navigation in an effect starts from the URL that Next just showed", () => {
  function RedirectFromB() {
    const navigation = useNavigation();
    const query = useQuery();
    useEffect(() => {
      if (query === "chatId=b") navigation.go("/app?chatId=c");
    }, [navigation, query]);
    return <span>{`at ${query}`}</span>;
  }
  const redirect = <RedirectFromB />;
  const at = (url: string) => (
    <mockNextUrl.Provider value={url}>
      <NavigationProvider>{redirect}</NavigationProvider>
    </mockNextUrl.Provider>
  );
  window.history.replaceState(null, "", "/app?chatId=a");
  const { rerender } = render(at("/app?chatId=a"));

  window.history.replaceState(null, "", "/app?chatId=b");
  rerender(at("/app?chatId=b"));

  expect(screen.getByText("at chatId=c")).toBeInTheDocument();
});
