import { act, render, screen } from "@tests/setup/test-utils";
import { useSWRConfig } from "swr";
import { FetchError } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import { useOpenedSharedChats } from "@/lib/chat/sharedChat";
import SharedAppPageLoader from "@/views/SharedAppPageLoader";

const CHAT_ID = "11111111-2222-3333-4444-555555555555";

jest.mock("@/lib/navigation/hooks", () => ({
  useAppPosition: () => ({ sharedChat: () => CHAT_ID }),
}));
jest.mock("@/views/SharedAppPage", () => ({
  __esModule: true,
  default: ({ chatSession }: { chatSession: unknown }) => (
    <p>{chatSession ? "chat" : "not found"}</p>
  ),
}));
const mockReads: {
  resolve: (session: unknown) => void;
  reject: (error: Error) => void;
}[] = [];
jest.mock("@/lib/fetcher", () => ({
  ...jest.requireActual<typeof import("@/lib/fetcher")>("@/lib/fetcher"),
  errorHandlingFetcher: () =>
    new Promise((resolve, reject) => mockReads.push({ resolve, reject })),
}));

// The cache that the page under test reads, to start a second read
let reload: () => void = () => {};
function Reload() {
  const { mutate } = useSWRConfig();
  reload = () => void mutate(SWR_KEYS.sharedChatSession(CHAT_ID));
  return null;
}

beforeEach(() => {
  mockReads.length = 0;
  useOpenedSharedChats.setState({ chats: [], gone: [] });
});

test("a late 404 of an older read does not hide a chat that a newer read loaded", async () => {
  render(
    <>
      <SharedAppPageLoader />
      <Reload />
    </>
  );
  // A second read starts while the first is out, as a revoked chat's does
  await act(async () => reload());
  expect(mockReads).toHaveLength(2);

  await act(async () => mockReads[1]!.resolve({ chat_session_id: CHAT_ID }));
  expect(await screen.findByText("chat")).toBeVisible();

  await act(async () =>
    mockReads[0]!.reject(new FetchError("Not found", 404, null))
  );
  expect(screen.getByText("chat")).toBeVisible();
});

test("a chat whose newest read finds nothing shows as not found", async () => {
  render(<SharedAppPageLoader />);
  await act(async () =>
    mockReads[0]!.reject(new FetchError("Not found", 404, null))
  );
  expect(await screen.findByText("not found")).toBeVisible();
});
