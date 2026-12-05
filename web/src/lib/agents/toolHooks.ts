"use client";

import useSWR from "swr";
import {
  errorHandlingFetcher,
  fetchErrorDetail,
  fetchErrorFrom,
  skipRetryOnAuthError,
} from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";

/** What an admin stores for the hook of one action of an agent: a Python
 * script that runs before each call of the action. */
export interface ToolHookDefinition {
  script: string;
  /** The arguments that the script sets. The model does not see them. */
  sets_arguments: string[];
  /** The chat request headers that the script reads, in lowercase. */
  reads_headers: string[];
}

export interface ToolHook extends ToolHookDefinition {
  integration_id: number;
  action_key: string;
  updated_at: string;
  updated_by: string | null;
}

/** A hook of a published plugin for an action of the agent. It runs before
 * the agent's own hook, for each user who has the plugin on. */
export interface PluginToolHook extends ToolHookDefinition {
  plugin_id: string;
  plugin_name: string;
  integration_id: number;
  action_key: string;
}

export type JsonValue =
  | string
  | number
  | boolean
  | null
  | JsonValue[]
  | { [key: string]: JsonValue };

/** The input of a script, as `hook_input()` gives it. */
export interface ToolHookSample {
  arguments: Record<string, JsonValue>;
  headers: Record<string, string>;
}

/** What a script does with a sample input. One of the first three is set. */
export interface ToolHookTrial {
  arguments: Record<string, JsonValue> | null;
  deny: string | null;
  error: string | null;
  printed: string;
}

/** The hooks of a saved agent. The user must be able to edit the agent. */
export function useAgentToolHooks(agentId: number) {
  return useSWR<ToolHook[], Error>(
    SWR_KEYS.agentToolHooks(agentId),
    errorHandlingFetcher,
    { onErrorRetry: skipRetryOnAuthError }
  );
}

/** The plugin hooks for the actions of a saved agent, in the order they
 * run. The user must be able to edit the agent. */
export function useAgentPluginToolHooks(agentId: number) {
  return useSWR<PluginToolHook[], Error>(
    SWR_KEYS.agentPluginToolHooks(agentId),
    errorHandlingFetcher,
    { onErrorRetry: skipRetryOnAuthError }
  );
}

interface ToolHookTestBody extends ToolHookSample {
  definition: ToolHookDefinition;
  tool: { integration: string; action: string };
}

async function request(
  url: string,
  method: "POST" | "PUT" | "DELETE",
  body?: ToolHookDefinition | ToolHookTestBody
): Promise<Response> {
  const res = await fetch(url, {
    method,
    headers:
      body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) {
    const error = await fetchErrorFrom(res, `Request failed (${res.status})`);
    error.message = fetchErrorDetail(error) ?? error.message;
    throw error;
  }
  return res;
}

export async function saveToolHook(
  agentId: number,
  integrationId: number,
  actionKey: string,
  definition: ToolHookDefinition
): Promise<ToolHook> {
  const res = await request(
    SWR_KEYS.adminAgentToolHook(agentId, integrationId, actionKey),
    "PUT",
    definition
  );
  return res.json();
}

export async function deleteToolHook(
  agentId: number,
  integrationId: number,
  actionKey: string
): Promise<void> {
  await request(
    SWR_KEYS.adminAgentToolHook(agentId, integrationId, actionKey),
    "DELETE"
  );
}

/** Runs the script on the sample. It stores nothing and calls no tool. */
export async function testToolHook(
  definition: ToolHookDefinition,
  tool: { integration: string; action: string },
  sample: ToolHookSample
): Promise<ToolHookTrial> {
  const res = await request(SWR_KEYS.adminToolHookTest, "POST", {
    definition,
    tool,
    ...sample,
  });
  return res.json();
}

/** The sample input in the test field, or null when the text is not a JSON
 * object with an `arguments` object and `headers` of strings. */
export function parseToolHookSample(text: string): ToolHookSample | null {
  let parsed: JsonValue;
  try {
    parsed = JSON.parse(text);
  } catch {
    return null;
  }
  if (!isRecord(parsed)) return null;
  const sampleArguments = parsed.arguments ?? {};
  const headers = parsed.headers ?? {};
  if (!isRecord(sampleArguments) || !isRecord(headers)) return null;
  const headerValues: Record<string, string> = {};
  for (const [name, value] of Object.entries(headers)) {
    if (typeof value !== "string") return null;
    headerValues[name] = value;
  }
  return { arguments: sampleArguments, headers: headerValues };
}

function isRecord(value: JsonValue): value is { [key: string]: JsonValue } {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
