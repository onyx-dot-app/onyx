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
    { ...chat, title: "A, renamed", unread: false, running: false },
    { ...chat, id: "b", title: "B", unread: false, running: false },
  ]);
});

test("a chat that changes while the viewer is elsewhere becomes unread", () => {
  const { remember, observe } = useOpenedSharedChats.getState();
  remember(chat);
  const read = () => useOpenedSharedChats.getState().chats[0];

  // The owner sends a message: the answer runs
  const later = "2026-12-14T11:00:00Z";
  observe("a", { is_processing: true, time_updated: later }, false);
  expect(read()).toMatchObject({
    running: true,
    unread: true,
    timeUpdated: later,
  });

  // Opened, then its next answer ends while it shows: it stays read
  remember(chat);
  observe("a", { is_processing: true, time_updated: later }, true);
  observe("a", { is_processing: false, time_updated: later }, true);
  expect(read()).toMatchObject({ running: false, unread: false });

  // An answer that ends while the viewer is elsewhere marks it
  observe("a", { is_processing: true, time_updated: later }, false);
  expect(read()?.unread).toBe(false);
  observe("a", { is_processing: false, time_updated: later }, false);
  expect(read()).toMatchObject({ running: false, unread: true });
});

test("a chat that is no longer shared leaves the list", () => {
  const { remember, forget } = useOpenedSharedChats.getState();
  remember(chat);
  remember({ ...chat, id: "b", title: "B" });
  forget("a");
  expect(useOpenedSharedChats.getState().chats.map((c) => c.id)).toEqual(["b"]);
});
