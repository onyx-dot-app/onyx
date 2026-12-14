import { useOpenedSharedChats } from "@/lib/chat/sharedChat";

const chat = { id: "a", title: "A", timeUpdated: "2026-12-14T10:00:00Z" };

beforeEach(() => useOpenedSharedChats.setState({ chats: [] }));

test("a chat opened again keeps its place and reads as read", () => {
  const { remember, setUnread } = useOpenedSharedChats.getState();
  remember(chat);
  remember({ ...chat, id: "b", title: "B" });
  setUnread("a", true);
  expect(useOpenedSharedChats.getState().chats[0]?.unread).toBe(true);

  remember({ ...chat, title: "A, renamed" });
  expect(useOpenedSharedChats.getState().chats).toEqual([
    { ...chat, title: "A, renamed", unread: false },
    { ...chat, id: "b", title: "B", unread: false },
  ]);
});
