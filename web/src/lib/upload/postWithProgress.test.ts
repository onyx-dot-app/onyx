/**
 * @jest-environment jsdom
 */

import {
  isUploadCancelled,
  postWithProgress,
  UploadRequestError,
} from "@/lib/upload/postWithProgress";
import { uploadFiles } from "@/lib/projects/svc";

class FakeXhr extends EventTarget {
  static last: FakeXhr | null = null;
  upload = new EventTarget();
  status = 0;
  responseText = "";
  method = "";
  url = "";
  body: FormData | null = null;
  aborted = false;

  constructor() {
    super();
    FakeXhr.last = this;
  }

  open(method: string, url: string): void {
    this.method = method;
    this.url = url;
  }

  send(body: FormData): void {
    this.body = body;
  }

  abort(): void {
    this.aborted = true;
    this.dispatchEvent(new Event("abort"));
    this.dispatchEvent(new Event("loadend"));
  }

  progress(loaded: number, total: number): void {
    const event = new ProgressEvent("progress", {
      lengthComputable: true,
      loaded,
      total,
    });
    this.upload.dispatchEvent(event);
  }

  respond(status: number, body: unknown): void {
    this.status = status;
    this.responseText = JSON.stringify(body);
    this.dispatchEvent(new Event("load"));
    this.dispatchEvent(new Event("loadend"));
  }
}

function lastXhr(): FakeXhr {
  if (!FakeXhr.last) throw new Error("no request was sent");
  return FakeXhr.last;
}

const realXhr = global.XMLHttpRequest;

beforeEach(() => {
  FakeXhr.last = null;
  Object.defineProperty(global, "XMLHttpRequest", {
    value: FakeXhr,
    configurable: true,
    writable: true,
  });
});

afterAll(() => {
  Object.defineProperty(global, "XMLHttpRequest", {
    value: realXhr,
    configurable: true,
    writable: true,
  });
});

function form(): FormData {
  const data = new FormData();
  data.append("file", new File(["hello"], "notes.txt", { type: "text/plain" }));
  return data;
}

test("posts the form and reports upload progress", async () => {
  const onProgress = jest.fn();
  const body = form();
  const result = postWithProgress<{ ok: boolean }>("/api/x", body, {
    onProgress,
  });
  const xhr = lastXhr();

  expect(xhr.method).toBe("POST");
  expect(xhr.url).toBe("/api/x");
  expect(xhr.body).toBe(body);

  xhr.progress(25, 100);
  xhr.progress(100, 100);
  expect(onProgress.mock.calls).toEqual([[0.25], [1]]);

  xhr.respond(200, { ok: true });
  await expect(result).resolves.toEqual({ ok: true });
});

test("rejects with the status and body on a failed response", async () => {
  const result = postWithProgress("/api/x", form());
  lastXhr().respond(413, { detail: "too large" });
  const error = await result.catch((e: unknown) => e);
  expect(error).toBeInstanceOf(UploadRequestError);
  expect(error).toMatchObject({
    status: 413,
    responseText: JSON.stringify({ detail: "too large" }),
  });
});

test("an abort signal cancels the request", async () => {
  const controller = new AbortController();
  const result = postWithProgress("/api/x", form(), {
    signal: controller.signal,
  });
  controller.abort();

  expect(lastXhr().aborted).toBe(true);
  const error = await result.catch((e: unknown) => e);
  expect(isUploadCancelled(error)).toBe(true);
});

test("a finished request stops listening to its abort signal", async () => {
  const controller = new AbortController();
  const remove = jest.spyOn(controller.signal, "removeEventListener");
  const result = postWithProgress("/api/x", form(), {
    signal: controller.signal,
  });
  lastXhr().respond(200, { ok: true });
  await result;

  expect(remove).toHaveBeenCalledWith("abort", expect.any(Function));
  controller.abort();
  expect(lastXhr().aborted).toBe(false);
});

test("an already aborted signal sends nothing", async () => {
  const controller = new AbortController();
  controller.abort();
  const error = await postWithProgress("/api/x", form(), {
    signal: controller.signal,
  }).catch((e: unknown) => e);
  expect(isUploadCancelled(error)).toBe(true);
  expect(FakeXhr.last).toBeNull();
});

test("project uploadFiles posts its fields through postWithProgress", async () => {
  const file = new File(["hello"], "notes.txt", { type: "text/plain" });
  const result = uploadFiles([file], 3, ["temp_1"], "incog_1");
  const xhr = lastXhr();

  expect(xhr.url).toBe("/api/user/projects/file/upload");
  expect(xhr.body?.getAll("files")).toHaveLength(1);
  expect(xhr.body?.get("project_id")).toBe("3");
  expect(xhr.body?.get("temp_ids")).toBe(JSON.stringify(["temp_1"]));
  expect(xhr.body?.get("incognito_session_id")).toBe("incog_1");

  const uploaded = { user_files: [], rejected_files: [] };
  xhr.respond(200, uploaded);
  await expect(result).resolves.toEqual(uploaded);
});
