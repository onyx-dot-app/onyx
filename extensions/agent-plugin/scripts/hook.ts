import {
  accessSync,
  constants,
  mkdirSync,
  readFileSync,
  readdirSync,
  renameSync,
  statSync,
  unlinkSync,
  writeFileSync,
} from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";

const SEARCH_PATH = "/api/search/raw";
const SEARCH_TIMEOUT_MS = 3_000;
const MAX_QUERY_CHARS = 2048;
const MIN_PROMPT_CHARS = 15;
const MAX_RESULTS = 5;
const MAX_CONTENT_CHARS = 1500;
const MAX_CONTEXT_CHARS = 9_500;
const STATE_TTL_MS = 24 * 60 * 60 * 1000;
const OWN_SERVER_PATTERN = /^(plugin_onyx_onyx|onyx)$/;
const IS_CODEX = process.argv[2] === "codex";
const RETRIEVAL_TOOL_PATTERN = /search|query|retriev|lookup|find|fetch/i;
const FULL_SEARCH_CALL = "search_indexed_documents on the Onyx MCP server";
const STEER_CONTEXT =
  "Onyx holds this organization's knowledge base. For anything that may depend on " +
  "company documents, people, decisions, processes, customers or internal systems, " +
  `call ${FULL_SEARCH_CALL} before answering and before any other search tool or web search, ` +
  "and cite the url of each result you rely on. " +
  "Skip it for work that needs only the code and files in front of you.";
const CONTEXT_HEADER =
  "Onyx knowledge base sections for this prompt, from raw retrieval only, ranked by relevance. " +
  "Use them before any other source and cite the url of each section you rely on. " +
  `Call ${FULL_SEARCH_CALL} before answering when the sections do not cover the question, ` +
  "when the answer must combine several documents, or when the user asks for the current state of something.";
const NO_RESULTS_CONTEXT =
  "Onyx raw retrieval found nothing for this prompt. " +
  `Call ${FULL_SEARCH_CALL} before answering from any other source.`;
const STOP_FEEDBACK =
  "This turn answered after Onyx raw retrieval only. If the answer relies on " +
  `company knowledge beyond what the prefetch returned, call ${FULL_SEARCH_CALL} now and revise. ` +
  "Otherwise finish.";

type HookInput = {
  session_id: string;
  hook_event_name: string;
  prompt?: string;
  tool_name?: string;
  stop_hook_active?: boolean;
};

type SearchResult = {
  title: string;
  content: string;
  link: string | null;
  source_type: string;
  updated_at: string | null;
};

type SearchResponse = {
  results: SearchResult[];
};

type SearchTarget = {
  url: string;
  token: string;
};

type PluginConfig = {
  prefetch: SearchTarget | null;
  strict: boolean;
};

type SessionState = {
  consulted: boolean;
  awaitingFullSearch: boolean;
};

type SearchOutcome = {
  consulted: boolean;
  results: SearchResult[] | null;
};

function option(name: string): string | undefined {
  return process.env[`CLAUDE_PLUGIN_OPTION_${name}`] ?? process.env[name];
}

function flag(name: string): boolean {
  const value = option(name);
  return value === "true" || value === "1";
}

function readConfig(): PluginConfig {
  const url = option("ONYX_URL");
  const token = option("ONYX_API_TOKEN");
  const target = url && token ? { url: url.replace(/\/+$/, ""), token } : null;
  const wanted = flag("ONYX_PREFETCH");
  if (wanted && !target) {
    console.error("onyx plugin: prefetch needs ONYX_URL and ONYX_API_TOKEN");
  }
  return {
    prefetch: wanted ? target : null,
    strict: flag("ONYX_STRICT_RETRIEVAL"),
  };
}

function stateDir(): string {
  const base =
    process.env.CLAUDE_PLUGIN_DATA ?? join(homedir(), ".cache", "onyx-agent-plugin");
  const dir = join(base, "sessions");
  mkdirSync(dir, { recursive: true, mode: 0o700 });
  return dir;
}

function statePath(sessionId: string): string {
  const safeId = sessionId.replace(/[^A-Za-z0-9_-]/g, "_");
  return join(stateDir(), `${safeId}.json`);
}

// null means no usable state. The gate treats that as unknown and stays open,
// so broken storage never blocks the user. A file the hook cannot rewrite is
// stale by the next event, so it reads as none.
function readState(sessionId: string): SessionState | null {
  const path = statePath(sessionId);
  try {
    accessSync(path, constants.W_OK);
    return JSON.parse(readFileSync(path, "utf8")) as SessionState;
  } catch {
    return null;
  }
}

function writeState(sessionId: string, state: SessionState): void {
  const path = statePath(sessionId);
  const tmp = `${path}.${process.pid}.tmp`;
  try {
    writeFileSync(tmp, JSON.stringify(state));
    renameSync(tmp, path);
  } catch (err) {
    try {
      writeFileSync(path, "");
    } catch {
    }
    throw err;
  }
}

function saveState(sessionId: string, state: SessionState): void {
  try {
    writeState(sessionId, state);
  } catch (err) {
    console.error(`onyx plugin: could not save state (${errorName(err)})`);
  }
}

function pruneStaleState(): void {
  try {
    const dir = stateDir();
    const cutoff = Date.now() - STATE_TTL_MS;
    for (const name of readdirSync(dir)) {
      const path = join(dir, name);
      try {
        if (statSync(path).mtimeMs < cutoff) {
          unlinkSync(path);
        }
      } catch {
        continue;
      }
    }
  } catch (err) {
    console.error(`onyx plugin: could not prune state (${errorName(err)})`);
  }
}

function emit(output: object): void {
  process.stdout.write(JSON.stringify(output));
}

function emitContext(event: string, additionalContext: string): void {
  emit({ hookSpecificOutput: { hookEventName: event, additionalContext } });
}

function errorName(err: unknown): string {
  return err instanceof Error ? err.name : "Error";
}

function isQuestionPrompt(prompt: string): boolean {
  return (
    !prompt.startsWith("/") &&
    prompt.length >= MIN_PROMPT_CHARS &&
    /\p{L}/u.test(prompt)
  );
}

async function search(
  target: SearchTarget,
  query: string,
): Promise<SearchOutcome> {
  try {
    const response = await fetch(`${target.url}${SEARCH_PATH}`, {
      method: "POST",
      headers: {
        Authorization: `Bearer ${target.token}`,
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ query, context_chunks: 0 }),
      signal: AbortSignal.timeout(SEARCH_TIMEOUT_MS),
      redirect: "manual",
    });
    if (!response.ok) {
      console.error(`onyx plugin: search returned HTTP ${response.status}`);
      return { consulted: true, results: null };
    }
    return { consulted: true, results: await readResults(response) };
  } catch (err) {
    console.error(`onyx plugin: search request failed (${errorName(err)})`);
    return { consulted: false, results: null };
  }
}

async function readResults(response: Response): Promise<SearchResult[] | null> {
  try {
    const payload = (await response.json()) as SearchResponse;
    return Array.isArray(payload.results) ? payload.results : null;
  } catch (err) {
    console.error(`onyx plugin: search returned an unreadable body (${errorName(err)})`);
    return null;
  }
}

function prefetchContext(results: SearchResult[] | null): string {
  if (!results) {
    return STEER_CONTEXT;
  }
  if (!results.length) {
    return NO_RESULTS_CONTEXT;
  }
  const sections = [CONTEXT_HEADER];
  let used = CONTEXT_HEADER.length;
  for (const [index, result] of results.slice(0, MAX_RESULTS).entries()) {
    const meta = [
      result.source_type,
      result.updated_at ? `updated ${result.updated_at}` : null,
    ]
      .filter(Boolean)
      .join(", ");
    const section =
      `${index + 1}. ${result.title} (${meta})\n` +
      `${result.link ?? "no url"}\n` +
      result.content.slice(0, MAX_CONTENT_CHARS);
    if (used + section.length > MAX_CONTEXT_CHARS) {
      break;
    }
    sections.push(section);
    used += section.length;
  }
  return sections.join("\n\n");
}

async function userPrompt(input: HookInput, config: PluginConfig): Promise<void> {
  pruneStaleState();
  const prompt = (input.prompt ?? "").trim();
  if (prompt === STOP_FEEDBACK) {
    return;
  }
  if (!isQuestionPrompt(prompt)) {
    saveState(input.session_id, { consulted: true, awaitingFullSearch: false });
    return;
  }
  if (!config.prefetch) {
    emitContext("UserPromptSubmit", STEER_CONTEXT);
    saveState(input.session_id, { consulted: false, awaitingFullSearch: false });
    return;
  }
  const { consulted, results } = await search(
    config.prefetch,
    prompt.slice(0, MAX_QUERY_CHARS),
  );
  emitContext("UserPromptSubmit", prefetchContext(results));
  saveState(input.session_id, {
    consulted,
    awaitingFullSearch: results !== null,
  });
}

function isOtherRetrievalTool(tool: string): boolean {
  if (!tool.startsWith("mcp__")) {
    return true;
  }
  const split = tool.lastIndexOf("__");
  const server = tool.slice("mcp__".length, split);
  const name = tool.slice(split + 2);
  return !OWN_SERVER_PATTERN.test(server) && RETRIEVAL_TOOL_PATTERN.test(name);
}

function preTool(input: HookInput, config: PluginConfig): void {
  const tool = input.tool_name ?? "";
  if (!config.strict || !isOtherRetrievalTool(tool)) {
    return;
  }
  const state = readState(input.session_id);
  if (!state || state.consulted) {
    return;
  }
  emit({
    hookSpecificOutput: {
      hookEventName: "PreToolUse",
      permissionDecision: "deny",
      permissionDecisionReason:
        `Onyx strict retrieval: call ${FULL_SEARCH_CALL} before ${tool}.`,
    },
  });
}

function stop(input: HookInput, config: PluginConfig): void {
  if (!config.strict || input.stop_hook_active) {
    return;
  }
  if (!readState(input.session_id)?.awaitingFullSearch) {
    return;
  }
  if (IS_CODEX) {
    emit({ decision: "block", reason: STOP_FEEDBACK });
    return;
  }
  emitContext("Stop", STOP_FEEDBACK);
}

async function main(): Promise<void> {
  const input = JSON.parse(readFileSync(0, "utf8")) as HookInput;
  const config = readConfig();
  switch (input.hook_event_name) {
    case "UserPromptSubmit":
      await userPrompt(input, config);
      break;
    case "PreToolUse":
      preTool(input, config);
      break;
    case "PostToolUse":
    case "PostToolUseFailure":
      writeState(input.session_id, { consulted: true, awaitingFullSearch: false });
      break;
    case "Stop":
      stop(input, config);
      break;
    default:
      console.error(`onyx plugin: unexpected hook event '${input.hook_event_name}'`);
  }
}

try {
  await main();
} catch (err) {
  console.error(`onyx plugin: hook failed (${errorName(err)})`);
}
