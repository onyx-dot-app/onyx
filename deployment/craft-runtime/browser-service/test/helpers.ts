import * as NodeFS from "node:fs";
import * as NodeFSP from "node:fs/promises";
import * as NodeHttp from "node:http";
import { createRequire, syncBuiltinESMExports } from "node:module";
import * as NodeNet from "node:net";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";
import type { BrowserContext } from "playwright-core";
import { encodeJson, FrameDecoder, KIND_JPEG } from "../src/framing.ts";
import { launchContext } from "../src/launch.ts";
import { BrowserService } from "../src/service.ts";

export const findChrome = (): string => {
  const fromEnv = process.env.ONYX_TEST_CHROME;
  if (fromEnv) return fromEnv;
  const root = NodePath.join(NodeOS.homedir(), ".cache", "ms-playwright");
  const builds = NodeFS.existsSync(root)
    ? NodeFS.readdirSync(root)
        .filter((name) => /^chromium-\d+$/.test(name))
        .sort((a, b) => Number(b.split("-")[1]) - Number(a.split("-")[1]))
    : [];
  for (const build of builds) {
    const chrome = NodePath.join(root, build, "chrome-linux64", "chrome");
    if (NodeFS.existsSync(chrome)) return chrome;
  }
  throw new Error("No Chromium found. Set ONYX_TEST_CHROME.");
};

// Chrome refuses its sandbox as root, for example in the CI container.
export const chromeArgs = [
  "--no-first-run",
  "--no-default-browser-check",
  "--disable-dev-shm-usage",
  "--disable-gpu",
  ...(process.getuid?.() === 0 ? ["--no-sandbox"] : []),
];

export const launchTestContext = async (dir: string): Promise<BrowserContext> =>
  launchContext({ binary: findChrome(), profile: NodePath.join(dir, "profile"), args: chromeArgs });

export type Service = {
  readonly socketPath: string;
  readonly sessionsRoot: string;
  readonly context: BrowserContext;
  readonly events: Array<{ readonly event: string; readonly chat: unknown }>;
  readonly browser: BrowserService;
  readonly stop: () => Promise<void>;
};

/** Starts a service on its own Chrome, or on context, in dir (default: a new temp dir). */
export const startService = async (options: { dir?: string; context?: BrowserContext } = {}): Promise<Service> => {
  const dir = options.dir ?? (await NodeFSP.mkdtemp(NodePath.join(NodeOS.tmpdir(), "onyx-browser-service-")));
  const socketPath = NodePath.join(dir, "service.sock");
  const sessionsRoot = NodePath.join(dir, "sessions");
  const downloadDir = NodePath.join(dir, "downloads");
  await NodeFSP.mkdir(sessionsRoot, { recursive: true });
  await NodeFSP.mkdir(downloadDir, { recursive: true });
  const context = options.context ?? (await launchTestContext(dir));
  const events: Service["events"] = [];
  const service = new BrowserService({
    context,
    sessionsRoot,
    downloadDir,
    log: (event, fields) => events.push({ event, chat: fields?.chat }),
  });
  await service.start();
  const server = NodeNet.createServer({ allowHalfOpen: true }, (socket) => service.handleConnection(socket));
  await new Promise<void>((resolve) => server.listen(socketPath, resolve));
  return {
    socketPath,
    sessionsRoot,
    context,
    events,
    browser: service,
    stop: async () => {
      await new Promise<void>((resolve) => server.close(() => resolve()));
      await context.close().catch(() => {});
      await NodeFSP.rm(dir, { recursive: true, force: true, maxRetries: 10, retryDelay: 100 });
    },
  };
};

type CallReply =
  | { readonly ok: true; readonly result: Record<string, unknown> }
  | { readonly ok: false; readonly error: { readonly code: string; readonly message: string } };

export const call = (
  socketPath: string,
  chat: string,
  method: string,
  params: Record<string, unknown> = {},
): Promise<CallReply> =>
  new Promise((resolve, reject) => {
    const socket = NodeNet.connect(socketPath);
    const decoder = new FrameDecoder();
    let reply: CallReply | null = null;
    socket.on("connect", () => socket.write(encodeJson({ op: "call", chat, method, params })));
    socket.on("data", (chunk: Buffer) => {
      for (const message of decoder.push(chunk))
        if (message.kind === 1) reply = message.value as CallReply;
    });
    socket.on("error", reject);
    socket.on("close", () => (reply ? resolve(reply) : reject(new Error("closed without reply"))));
  });

export const ok = async (
  socketPath: string,
  chat: string,
  method: string,
  params: Record<string, unknown> = {},
) => {
  const reply = await call(socketPath, chat, method, params);
  if (!reply.ok) throw new Error(`${method} failed: ${reply.error.code}: ${reply.error.message}`);
  return reply.result;
};

type ViewerMessage = Record<string, unknown> & { readonly type: string };

export class ViewerClient {
  readonly messages: Array<ViewerMessage> = [];
  readonly frames: Array<Buffer> = [];
  autoAck = false;
  private readonly socket: NodeNet.Socket;
  private readonly waiters = new Set<() => void>();

  private constructor(socket: NodeNet.Socket) {
    this.socket = socket;
    const decoder = new FrameDecoder();
    socket.on("data", (chunk: Buffer) => {
      for (const message of decoder.push(chunk)) {
        if (message.kind === KIND_JPEG) {
          this.frames.push(message.data);
          if (this.autoAck) this.send({ type: "ack" });
        } else this.messages.push(message.value as ViewerMessage);
      }
      for (const wake of this.waiters) wake();
    });
    socket.on("close", () => {
      for (const wake of this.waiters) wake();
    });
  }

  static connect(socketPath: string, chat: string): Promise<ViewerClient> {
    return new Promise((resolve, reject) => {
      const socket = NodeNet.connect(socketPath);
      socket.on("connect", () => {
        socket.write(encodeJson({ op: "view", chat }));
        resolve(new ViewerClient(socket));
      });
      socket.on("error", reject);
    });
  }

  send(value: Record<string, unknown>) {
    this.socket.write(encodeJson(value));
  }

  /** One write, so the service reads the messages in one chunk. */
  sendAll(values: ReadonlyArray<Record<string, unknown>>) {
    this.socket.write(Buffer.concat(values.map((value) => encodeJson(value))));
  }

  async waitFor<A>(check: () => A | undefined | null | false, timeoutMs = 10_000): Promise<A> {
    const deadline = Date.now() + timeoutMs;
    for (;;) {
      const value = check();
      if (value) return value;
      if (Date.now() > deadline) throw new Error("ViewerClient.waitFor timed out");
      await new Promise<void>((resolve) => {
        const wake = () => {
          this.waiters.delete(wake);
          clearTimeout(timer);
          resolve();
        };
        const timer = setTimeout(wake, 100);
        this.waiters.add(wake);
      });
    }
  }

  message(type: string, match: (message: ViewerMessage) => boolean = () => true) {
    return this.waitFor(() => this.messages.find((m) => m.type === type && match(m)));
  }

  close() {
    this.socket.destroy();
  }
}

export const waitUntil = async (check: () => boolean | Promise<boolean>, timeoutMs = 10_000) => {
  const deadline = Date.now() + timeoutMs;
  while (!(await check())) {
    if (Date.now() > deadline) throw new Error("waitUntil timed out");
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
};

/** Runs `then` once, after the next call to the fs/promises function `name` and before it returns. */
export const afterNextCall = (name: "mkdtemp" | "readdir" | "realpath", then: () => Promise<unknown>) => {
  const fsp = createRequire(import.meta.url)("node:fs/promises") as Record<string, (...args: Array<unknown>) => unknown>;
  const original = fsp[name]!;
  fsp[name] = async (...args: Array<unknown>) => {
    fsp[name] = original;
    syncBuiltinESMExports();
    const result = await original(...args);
    await then();
    return result;
  };
  syncBuiltinESMExports();
};

export const rawSocket = (socketPath: string): Promise<NodeNet.Socket> =>
  new Promise((resolve, reject) => {
    const socket = NodeNet.connect(socketPath);
    socket.on("connect", () => resolve(socket));
    socket.on("error", reject);
  });

const PAGES: Record<string, string> = {
  // Long enough to pass a 2 s check deadline, short enough not to hold the site's renderer.
  "/spin-a-while": `<!doctype html><title>Spin</title>
    <script>setTimeout(() => { const end = Date.now() + 5_000; while (Date.now() < end) {} }, 100)</script>`,
  "/spin": `<!doctype html><title>Spin</title><button id="go">Go</button>
    <script>setTimeout(() => { for (;;) {} }, 100)</script>`,
  "/ask": `<!doctype html><title>Ask</title><button id="ask" onclick="alert('sure?')">Ask</button>`,
  "/target": `<!doctype html><title>Target</title>
    <button id="go" onclick="fetch('/hit')">Go</button>`,
  "/form": `<!doctype html><title>Form page</title>
    <button id="btn" style="position:absolute;left:100px;top:100px;width:200px;height:60px" onclick="document.getElementById('out').textContent='clicked '+(++window.n)">Press me</button>
    <p id="out">not clicked</p>
    <label>Name <input id="name"></label>
    <a href="/second">Second page</a>
    <script>window.n=0</script>`,
  "/second": `<!doctype html><title>Second page</title><h1>Second</h1>`,
  "/animated": `<!doctype html><title>Animated</title>
    <div id="box" style="width:100px;height:100px;background:red;position:absolute"></div>
    <script>let x=0;setInterval(()=>{x=(x+7)%600;document.getElementById('box').style.left=x+'px'},16)</script>`,
  "/upload": `<!doctype html><title>Upload</title>
    <input id="file" type="file" style="position:absolute;left:50px;top:50px;width:300px;height:40px"
      onchange="document.getElementById('picked').textContent='picked '+this.files[0].name">
    <p id="picked">none</p>`,
  "/upload-rewrite": `<!doctype html><title>Upload rewrite</title>
    <input id="file" type="file" style="position:absolute;left:50px;top:50px;width:300px;height:40px"
      onclick="setTimeout(()=>history.replaceState(null,'','/upload-rewrite?rewritten'),300)"
      onchange="document.getElementById('picked').textContent='picked '+this.files[0].name">
    <p id="picked">none</p>`,
  "/download-page": `<!doctype html><title>Downloads</title><a id="dl" href="/file.txt">Get file</a>`,
  "/busy-frame": `<!doctype html><title>Busy frame</title>
    <button id="go" onclick="this.textContent='clicked'">Go</button>
    <iframe id="ad" src="/second"></iframe>
    <script>setTimeout(()=>{document.getElementById('ad').src='/second?reloaded'},300)</script>`,
  "/rewrite": `<!doctype html><title>Rewrite</title>
    <button id="go" onclick="this.textContent='clicked'">Go</button>
    <script>setTimeout(()=>history.replaceState(null,'','/rewrite?ready'),300)</script>`,
  "/retitle": `<!doctype html><title>Before</title><script>setTimeout(()=>{document.title='After'},300)</script>`,
  "/alert": `<!doctype html><title>Alert</title><script>setTimeout(()=>alert('hi'),100)</script>`,
  "/download-storm": `<!doctype html><title>Storm</title><script>
    let left = 40;
    const timer = setInterval(() => {
      const a = document.createElement("a");
      a.href = URL.createObjectURL(new Blob(["x".repeat(1000)]));
      a.download = "storm.bin";
      a.click();
      if (--left === 0) clearInterval(timer);
    }, 100);</script>`,
  "/key-alert": `<!doctype html><title>Key alert</title><input id="field" autofocus onkeydown="alert('key')">`,
  "/popup-download": `<!doctype html><title>Popup download</title>
    <button id="pop" onclick="window.open('/big-download','_blank','noopener')">Download</button>`,
  "/popup": `<!doctype html><title>Opener</title><a id="pop" href="/second" target="_blank">Open popup</a>`,
  "/blank-frame-alert": `<!doctype html><title>Blank frame alert</title>
    <iframe srcdoc="<script>setTimeout(()=>alert('from a blank frame'),100)</script>"></iframe>`,
  "/frame-alert": `<!doctype html><title>Frame alert</title><script>setTimeout(()=>alert('from frame'),100)</script>`,
  "/frame-upload": `<!doctype html><title>Frame upload</title>
    <input id="file" type="file">`,
};

export type Site = {
  readonly url: string;
  readonly crossUrl: string;
  readonly stop: () => Promise<void>;
  readonly bigDownloadsStopped: number;
  // Clicks on the #go button of /target.
  readonly targetHits: number;
  readonly bigDownloadsPeak: number;
};

export const startSite = async (): Promise<Site> => {
  let bigDownloadsStopped = 0;
  let targetHits = 0;
  let flipped = false;
  let bigDownloadsRunning = 0;
  let bigDownloadsPeak = 0;
  const server = NodeHttp.createServer((request, response) => {
    const url = new URL(request.url ?? "/", "http://site");
    const path = url.pathname;
    if (path === "/big-download") {
      response.writeHead(200, {
        "content-type": "application/octet-stream",
        "content-disposition": 'attachment; filename="big.bin"',
      });
      bigDownloadsRunning += 1;
      bigDownloadsPeak = Math.max(bigDownloadsPeak, bigDownloadsRunning);
      const chunk = Buffer.alloc(Number(url.searchParams.get("chunkMiB") ?? 16) * 1024 * 1024);
      let left = Number(url.searchParams.get("chunks") ?? 32);
      const timer = setInterval(() => {
        if (response.destroyed || response.writableNeedDrain) return;
        left -= 1;
        if (left > 0) response.write(chunk);
        else {
          clearInterval(timer);
          response.end(chunk);
        }
      }, 100);
      response.on("close", () => {
        clearInterval(timer);
        bigDownloadsRunning -= 1;
        if (!response.writableFinished) bigDownloadsStopped += 1;
      });
      return;
    }
    if (path === "/file.txt") {
      response.writeHead(200, {
        "content-type": "application/octet-stream",
        "content-disposition": 'attachment; filename="report.txt"',
      });
      response.end("downloaded content");
      return;
    }
    if (path === "/long-name") {
      response.writeHead(200, {
        "content-type": "application/octet-stream",
        "content-disposition": `attachment; filename*=UTF-8''${encodeURIComponent(`${"文".repeat(100)}.txt`)}`,
      });
      response.end("long");
      return;
    }
    if (path === "/flip") {
      // The first load is a page; later loads redirect to the other site.
      const port = (server.address() as NodeNet.AddressInfo).port;
      if (flipped) response.writeHead(302, { location: `http://localhost:${port}/form` }).end();
      else response.writeHead(200, { "content-type": "text/html" }).end("<!doctype html><title>Flip</title>");
      flipped = true;
      return;
    }
    if (path === "/hop") {
      const port = (server.address() as NodeNet.AddressInfo).port;
      response.writeHead(302, { location: `http://localhost:${port}${url.searchParams.get("to") ?? "/form"}` }).end();
      return;
    }
    if (path === "/leave") {
      const port = (server.address() as NodeNet.AddressInfo).port;
      response.writeHead(200, { "content-type": "text/html" }).end(
        `<!doctype html><title>Leaving</title><button id="go" disabled>Go</button>
        <script>setTimeout(() => { location.href = "http://localhost:${port}/target"; }, 500)</script>`,
      );
      return;
    }
    if (path === "/hit") {
      targetHits += 1;
      response.writeHead(204).end();
      return;
    }
    if (path === "/shadow-frame") {
      const port = (server.address() as NodeNet.AddressInfo).port;
      response.writeHead(200, { "content-type": "text/html" }).end(
        `<!doctype html><title>Shadow frame</title><div id="host"></div>
        <script>
          const root = document.getElementById("host").attachShadow({ mode: "open" });
          root.innerHTML = '<iframe style="width:400px;height:200px" src="http://localhost:${port}/form"></iframe>';
        </script>`,
      );
      return;
    }
    if (path === "/spin-frame") {
      // A site of its own (Chrome sends *.localhost to loopback), so its busy renderer holds no
      // other test's frames.
      const port = (server.address() as NodeNet.AddressInfo).port;
      response.writeHead(200, { "content-type": "text/html" }).end(
        `<!doctype html><title>Spin frame</title>
        <iframe src="http://spin.localhost:${port}/spin-a-while"></iframe>`,
      );
      return;
    }
    if (path === "/nest") {
      // Frames of this site, depth deep, and in the deepest the other site.
      const port = (server.address() as NodeNet.AddressInfo).port;
      const depth = Number(url.searchParams.get("depth"));
      const inner = depth > 0 ? `/nest?depth=${depth - 1}` : `http://localhost:${port}/form`;
      response.writeHead(200, { "content-type": "text/html" }).end(
        `<!doctype html><body style="margin:0"><iframe style="border:0;width:300px;height:300px" src="${inner}"></iframe>`,
      );
      return;
    }
    if (path === "/cross-frame") {
      const port = (server.address() as NodeNet.AddressInfo).port;
      const inner = url.searchParams.get("inner") ?? "";
      response.writeHead(200, { "content-type": "text/html" }).end(
        `<!doctype html><title>Cross frame</title>
        <iframe src="http://localhost:${port}/${inner}"></iframe>`,
      );
      return;
    }
    const body = PAGES[path];
    if (body === undefined) {
      response.writeHead(404).end();
      return;
    }
    response.writeHead(200, { "content-type": "text/html" }).end(body);
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const address = server.address() as NodeNet.AddressInfo;
  return {
    url: `http://127.0.0.1:${address.port}`,
    crossUrl: `http://localhost:${address.port}`,
    get targetHits() {
      return targetHits;
    },
    get bigDownloadsStopped() {
      return bigDownloadsStopped;
    },
    get bigDownloadsPeak() {
      return bigDownloadsPeak;
    },
    stop: () =>
      new Promise((resolve) => {
        server.closeAllConnections();
        server.close(() => resolve());
      }),
  };
};
