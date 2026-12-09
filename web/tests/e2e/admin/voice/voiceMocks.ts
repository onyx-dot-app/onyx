import type { Page, Route } from "@playwright/test";

export type RequestBody = Record<string, unknown>;

/** A model row of a mocked provider view. */
export interface MockModel {
  id: number;
  name: string;
  display_name: string;
  is_enabled: boolean;
  supports_chat?: boolean;
  supports_decisions?: boolean;
  supports_stt?: boolean;
  supports_tts?: boolean;
}

/** A provider as the admin listing returns it. Voice rows unless the
 *  provider says otherwise. */
export interface MockProvider {
  id: number;
  name: string | null;
  provider: string;
  purpose?: "chat" | "decision" | "voice";
  api_key: string | null;
  api_secret?: string | null;
  api_base: string | null;
  voice_config?: Record<string, unknown> | null;
  model_configurations: MockModel[];
}

export interface MockDefaults {
  default_stt?: { provider_id: number; model_name: string } | null;
  default_tts?: { provider_id: number; model_name: string } | null;
}

function providerView(provider: MockProvider): RequestBody {
  return {
    api_version: null,
    custom_config: null,
    is_public: true,
    is_auto_mode: false,
    groups: [],
    personas: [],
    deployment_name: null,
    next_model_configuration_offset: null,
    api_secret: null,
    voice_config: null,
    purpose: "voice",
    ...provider,
    model_configurations: provider.model_configurations.map((model) => ({
      supports_chat: false,
      supports_image_input: false,
      supports_reasoning: false,
      max_input_tokens: null,
      ...model,
    })),
  };
}

/** Serves `providers` as every admin provider listing, and one provider by id. */
export async function mockAdminProviders(
  page: Page,
  providers: MockProvider[],
  defaults: MockDefaults = {}
): Promise<void> {
  await page.route("**/api/admin/llm/provider?*", async (route: Route) => {
    if (route.request().method() !== "GET") {
      await route.fallback();
      return;
    }
    await route.fulfill({
      status: 200,
      json: {
        providers: providers.map(providerView),
        default_text: null,
        default_vision: null,
        default_chat_naming: null,
        default_search_selection: null,
        default_stt: defaults.default_stt ?? null,
        default_tts: defaults.default_tts ?? null,
      },
    });
  });
  await page.route(/\/api\/admin\/llm\/provider\/\d+$/, async (route) => {
    const id = Number(new URL(route.request().url()).pathname.split("/").pop());
    const provider = providers.find((p) => p.id === id);
    if (route.request().method() !== "GET" || !provider) {
      await route.fallback();
      return;
    }
    await route.fulfill({ status: 200, json: providerView(provider) });
  });
}

/** Records the provider test and save requests, and answers them with success. */
export async function captureProviderSaves(page: Page): Promise<{
  tests: RequestBody[];
  saves: RequestBody[];
}> {
  const tests: RequestBody[] = [];
  const saves: RequestBody[] = [];
  await page.route("**/api/admin/llm/test", async (route) => {
    tests.push(route.request().postDataJSON() as RequestBody);
    await route.fulfill({ status: 200, json: null });
  });
  await page.route(
    /\/api\/admin\/llm\/provider(\?is_creation=true)?$/,
    async (route) => {
      if (route.request().method() !== "PUT") {
        await route.fallback();
        return;
      }
      const body = route.request().postDataJSON() as RequestBody;
      saves.push(body);
      await route.fulfill({
        status: 200,
        json: providerView({
          id: typeof body.id === "number" ? body.id : 999,
          name: typeof body.name === "string" ? body.name : null,
          provider: String(body.provider),
          purpose: body.purpose === "chat" ? "chat" : "voice",
          api_key: null,
          api_base: null,
          model_configurations: [],
        }),
      });
    }
  );
  return { tests, saves };
}

/** Records the decision provider test and save requests, and answers them
 *  with success. */
export async function captureDecisionProviderSaves(page: Page): Promise<{
  tests: RequestBody[];
  saves: RequestBody[];
}> {
  const tests: RequestBody[] = [];
  const saves: RequestBody[] = [];
  await page.route("**/api/admin/llm/decision-provider/test", async (route) => {
    tests.push(route.request().postDataJSON() as RequestBody);
    await route.fulfill({ status: 200, json: null });
  });
  await page.route(/\/api\/admin\/llm\/decision-provider$/, async (route) => {
    if (route.request().method() !== "PUT") {
      await route.fallback();
      return;
    }
    const body = route.request().postDataJSON() as RequestBody;
    saves.push(body);
    await route.fulfill({
      status: 200,
      json: providerView({
        id: typeof body.id === "number" ? body.id : 998,
        name: typeof body.name === "string" ? body.name : null,
        provider: String(body.provider),
        purpose: "decision",
        api_key: null,
        api_base: null,
        model_configurations: [],
      }),
    });
  });
  return { tests, saves };
}

/** The save's model rows, by name. */
export function savedModels(save: RequestBody | undefined): RequestBody[] {
  const models = save?.model_configurations;
  return Array.isArray(models) ? models : [];
}
