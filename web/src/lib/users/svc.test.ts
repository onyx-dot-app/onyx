/** @jest-environment jsdom */

import { mutate } from "swr";
import { logout } from "@/lib/users/svc";
import { SWR_KEYS } from "@/lib/swr-keys";
import {
  clearWindowPlaces,
  getWindowPlaces,
  rememberWindowPlace,
} from "@/lib/sidebar/windowPlaces";

jest.mock("swr", () => ({ mutate: jest.fn() }));

beforeEach(() => {
  sessionStorage.clear();
  localStorage.clear();
  localStorage.setItem("onyx:draft:chat:new", "chat draft");
  sessionStorage.setItem("onyx:unseen-runs:v1", '[["chat-1","done"]]');
  localStorage.setItem("onyx:draft:chat:session", "chat draft");
  localStorage.setItem("unrelated-preference", "keep");
  sessionStorage.setItem("unrelated-preference", "keep");
  sessionStorage.setItem("onyx:draft:craft:new", "legacy draft");
  sessionStorage.setItem("onyx:draft:craft:user:new", "welcome draft");
  sessionStorage.setItem("onyx:draft:craft:user:session", "session draft");
  sessionStorage.setItem("onyx:draft:scheduledTask::user:new", "task draft");
  sessionStorage.setItem(
    "onyx:craft:directories:v1:user:session",
    "private names"
  );
  sessionStorage.setItem(
    "onyx:craft:outputs:v1:user:session",
    "private outputs"
  );
  sessionStorage.setItem(
    "onyx:craft:output-thumbnails:v1:user",
    "private bytes"
  );
  // The store caches places in memory, which outlives the storage clear.
  clearWindowPlaces();
  rememberWindowPlace("chat", "/app?chatId=private-chat");
});

afterEach(() => jest.restoreAllMocks());

test("successful logout removes saved session data and preserves unrelated preferences", async () => {
  const response = new Response(null, { status: 204 });
  jest.spyOn(global, "fetch").mockResolvedValue(response);

  expect(await logout()).toBe(response);

  expect(sessionStorage.getItem("unrelated-preference")).toBe("keep");
  expect(sessionStorage.length).toBe(1);
  expect(localStorage.getItem("onyx:draft:chat:new")).toBeNull();
  expect(localStorage.getItem("onyx:draft:chat:session")).toBeNull();
  expect(sessionStorage.getItem("onyx:unseen-runs:v1")).toBeNull();
  expect(localStorage.getItem("unrelated-preference")).toBe("keep");
  expect(getWindowPlaces()).toEqual({});
  expect(mutate).toHaveBeenCalledWith(SWR_KEYS.me, null, { revalidate: false });
});

test("failed logout retains the signed-in user's saved data", async () => {
  const response = new Response(null, { status: 500 });
  jest.spyOn(global, "fetch").mockResolvedValue(response);

  expect(await logout()).toBe(response);

  expect(sessionStorage.getItem("onyx:draft:craft:user:new")).toBe(
    "welcome draft"
  );
  expect(mutate).not.toHaveBeenCalled();
});

test("unavailable browser storage does not prevent successful logout", async () => {
  const response = new Response(null, { status: 204 });
  jest.spyOn(global, "fetch").mockResolvedValue(response);
  jest.spyOn(window, "sessionStorage", "get").mockImplementation(() => {
    throw new DOMException("Storage unavailable", "SecurityError");
  });

  expect(await logout()).toBe(response);
  expect(mutate).toHaveBeenCalledWith(SWR_KEYS.me, null, { revalidate: false });
});
