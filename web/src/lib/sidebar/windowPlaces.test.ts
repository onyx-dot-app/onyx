/**
 * @jest-environment jsdom
 */
import type * as WindowPlacesModule from "@/lib/sidebar/windowPlaces";

// The store reads storage once per page; a fresh module is a fresh page.
function freshStore(): typeof WindowPlacesModule {
  jest.resetModules();
  return jest.requireActual<typeof WindowPlacesModule>(
    "@/lib/sidebar/windowPlaces"
  );
}

beforeEach(() => window.sessionStorage.clear());

test("a remembered place outlives a reload of the tab", () => {
  freshStore().rememberWindowPlace("customize", "/app/customize/plugins");
  expect(freshStore().getWindowPlaces()).toEqual({
    customize: "/app/customize/plugins",
  });
});

test("a window forgets its place only when it is the given page", () => {
  const store = freshStore();
  store.rememberWindowPlace("chat", "/app?chatId=a");
  store.forgetWindowPlace("chat", "/app?chatId=b");
  expect(store.getWindowPlaces().chat).toBe("/app?chatId=a");
  store.forgetWindowPlace("chat", "/app?chatId=a");
  expect(store.getWindowPlaces().chat).toBeUndefined();
});

test("a deleted chat leaves every window that shows it", () => {
  const store = freshStore();
  store.rememberWindowPlace("chat", "/app?chatId=a");
  store.rememberWindowPlace("scheduled", "/app?chatId=b&scheduledTaskId=t");
  store.rememberWindowPlace("customize", "/app/customize/skills");

  store.forgetChatPlaces("a");
  expect(store.getWindowPlaces()).toEqual({
    scheduled: "/app?chatId=b&scheduledTaskId=t",
    customize: "/app/customize/skills",
  });

  store.forgetChatPlaces();
  expect(store.getWindowPlaces()).toEqual({
    customize: "/app/customize/skills",
  });
});

test("a page moves to the window that remembers it last", () => {
  const store = freshStore();
  store.rememberWindowPlace("chat", "/app?chatId=run");
  store.rememberWindowPlace("scheduled", "/app?chatId=run");
  expect(store.getWindowPlaces()).toEqual({ scheduled: "/app?chatId=run" });
});

test("clearing forgets every place, also after a reload", () => {
  freshStore().rememberWindowPlace("customize", "/app/customize/agents");
  freshStore().clearWindowPlaces();
  expect(freshStore().getWindowPlaces()).toEqual({});
});

test("a failed write still removes the places that change with it", () => {
  const store = freshStore();
  store.rememberWindowPlace("scheduled", "/app?chatId=run");
  jest.spyOn(Storage.prototype, "setItem").mockImplementation((key: string) => {
    throw new DOMException(`full: ${key}`, "QuotaExceededError");
  });
  try {
    store.rememberWindowPlace("chat", "/app?chatId=run");
  } finally {
    jest.restoreAllMocks();
  }
  expect(freshStore().getWindowPlaces()).toEqual({});
});

test("blocked storage keeps places for the page and does not throw", () => {
  const store = freshStore();
  jest.spyOn(window, "sessionStorage", "get").mockImplementation(() => {
    throw new DOMException("blocked", "SecurityError");
  });
  try {
    expect(store.getWindowPlaces()).toEqual({});
    store.rememberWindowPlace("customize", "/app/customize/plugins");
    expect(store.getWindowPlaces().customize).toBe("/app/customize/plugins");
  } finally {
    jest.restoreAllMocks();
  }
});
