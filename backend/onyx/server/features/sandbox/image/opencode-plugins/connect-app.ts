
import type { Plugin } from "@opencode-ai/plugin";
import type { tool as ToolFactory } from "@opencode-ai/plugin/tool";

const SDK_TOOL_PATHS = [
  "/home/sandbox/.opencode/node_modules/@opencode-ai/plugin/dist/tool.js",
  "/home/sandbox/.config/opencode/node_modules/@opencode-ai/plugin/dist/tool.js",
];

async function loadToolFactory(): Promise<typeof ToolFactory> {
  for (const path of SDK_TOOL_PATHS) {
    try {
      return (await import(path)).tool;
    } catch {
      continue;
    }
  }
  throw new Error("could not resolve the @opencode-ai/plugin tool helper");
}

export const ConnectApp: Plugin = async () => {
  const tool = await loadToolFactory();

  return {
    tool: {
      connect_app: tool({
        description:
          "Ask the user to connect an org app you aren't set up to use yet. " +
          "Pass the app's numeric ID (as listed under 'Connectable apps' in AGENTS.md). " +
          "This pauses for the user to connect it. If this returns normally the " +
          "app is connected and you can use it; if it is denied, do not retry — " +
          "offer an alternative.",
        args: {
          external_app_id: tool.schema
            .number()
            .int()
            .describe("Numeric ID of the connectable app, e.g. 42"),
          reason: tool.schema
            .string()
            .optional()
            .describe("One short sentence on why you need it, shown to the user"),
        },
        async execute(args, context) {
          try {
            await context.ask({
              permission: "connect_app",
              patterns: [String(args.external_app_id)],
              always: [],
              metadata: {
                external_app_id: args.external_app_id,
                reason: args.reason ?? "",
              },
            });
          } catch {
            return (
              `The user declined to connect external app ${args.external_app_id}. ` +
              `Do not retry connecting ` +
              `it; offer an alternative or proceed without it.`
            );
          }
          return `External app ${args.external_app_id} is connected. You can use it now.`;
        },
      }),
    },
  };
};

export default ConnectApp;
