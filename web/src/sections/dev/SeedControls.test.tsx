import {
  act,
  deferred,
  render,
  screen,
  setupUser,
} from "@tests/setup/test-utils";
import { mockFetch } from "@tests/setup/integrationTestUtils";
import { marketplacePlugins } from "@/lib/dev/marketplaceExamples";
import { useExamples } from "@/lib/dev/hooks";
import { SWR_KEYS } from "@/lib/swr-keys";
import { SeedControls } from "./Seeds";

jest.mock("@/hooks/useChatSessions", () => () => ({
  refreshChatSessions: jest.fn(),
}));

jest.mock("next/navigation", () => ({
  ...jest.requireActual("@tests/setup/mocks/nextNavigation").nextNavigationMock,
  usePathname: () => window.location.pathname,
  useSearchParams: () => new URLSearchParams(window.location.search),
}));

function Panel() {
  const examples = useExamples("member");
  return <SeedControls {...examples} />;
}

afterEach(() => {
  jest.restoreAllMocks();
  window.history.replaceState(null, "", "/");
});

it.each([
  ["/app?chatId=ordinary", "/app?chatId=ordinary"],
  ["/app?chatId=demo", "/app"],
  ["/app?chatId=another-demo", "/app"],
])(
  "checks the active URL %s when clearing finishes",
  async (current, expected) => {
    const user = setupUser();
    window.history.replaceState(null, "", "/app?chatId=demo");
    const clear = deferred<void>();
    const url = SWR_KEYS.devChats;
    mockFetch({
      [url]: { ids: ["demo", "another-demo"], total: 2, kept: 0 },
      ["POST " + url + "/clear"]: async () => {
        await clear.promise;
        return { ids: [], total: 2, kept: 0 };
      },
    });
    render(<Panel />);
    await user.click(
      await screen.findByRole("button", { name: "Clear demo chats" })
    );
    window.history.replaceState(null, "", current);
    await act(async () => clear.resolve());
    await screen.findByRole("button", { name: "Seed 2 chats" });
    expect(window.location.pathname + window.location.search).toBe(expected);
  }
);

it.each(["Clear demo plugins and marketplaces", "Clear all demos"])(
  "%s returns an open demo marketplace to the list",
  async (action) => {
    const user = setupUser();
    const list = "/app/customize/plugins?marketplaces=";
    window.history.replaceState(null, "", list);
    mockFetch({ [SWR_KEYS.devChats]: { ids: [], total: 2, kept: 0 } });
    render(<Panel />);
    await user.click(
      await screen.findByRole("button", {
        name: /Seed \d+ plugins and \d+ marketplaces/i,
      })
    );
    window.history.replaceState(
      null,
      "",
      list + marketplacePlugins[0]!.marketplace.id
    );
    await user.click(await screen.findByRole("button", { name: action }));
    expect(window.location.pathname + window.location.search).toBe(list);
  }
);
