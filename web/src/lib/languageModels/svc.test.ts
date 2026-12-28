import {
  fetchAzureModels,
  deleteDefaultChatNamingModel,
  setDefaultChatNamingModel,
  deleteDefaultSearchSelectionModel,
  setDefaultSearchSelectionModel,
} from "@/lib/languageModels/svc";

describe("chat naming model default", () => {
  afterEach(() => {
    jest.restoreAllMocks();
  });

  it("saves the selected provider and model", async () => {
    const fetchSpy = jest
      .spyOn(global, "fetch")
      .mockResolvedValue(new Response(null, { status: 204 }));

    await setDefaultChatNamingModel(7, "gpt-6-luna");

    expect(fetchSpy).toHaveBeenCalledWith(
      "/api/admin/llm/default-chat-naming",
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ provider_id: 7, model_name: "gpt-6-luna" }),
      }
    );
  });

  it("clears chat naming without writing another default", async () => {
    const fetchSpy = jest
      .spyOn(global, "fetch")
      .mockResolvedValue(new Response(null, { status: 204 }));

    await deleteDefaultChatNamingModel();

    expect(fetchSpy).toHaveBeenCalledTimes(1);
    expect(fetchSpy).toHaveBeenCalledWith(
      "/api/admin/llm/default-chat-naming",
      {
        method: "DELETE",
      }
    );
  });

  it.each([
    ["saving", () => setDefaultChatNamingModel(7, "gpt-6-luna")],
    ["clearing", deleteDefaultChatNamingModel],
  ])("reports API errors while %s", async (_action, mutateDefault) => {
    jest.spyOn(global, "fetch").mockResolvedValue(
      new Response(JSON.stringify({ detail: "Provider is unavailable" }), {
        status: 400,
        headers: { "Content-Type": "application/json" },
      })
    );

    await expect(mutateDefault()).rejects.toThrow("Provider is unavailable");
  });
});

describe("Search selection model default", () => {
  afterEach(() => jest.restoreAllMocks());

  it("saves a provider/model independently from chat naming", async () => {
    const fetchSpy = jest
      .spyOn(global, "fetch")
      .mockResolvedValue(new Response(null, { status: 204 }));
    await setDefaultSearchSelectionModel(8, "search-mini");
    expect(fetchSpy).toHaveBeenCalledTimes(1);
    expect(fetchSpy).toHaveBeenCalledWith(
      "/api/admin/llm/default-search-selection",
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ provider_id: 8, model_name: "search-mini" }),
      }
    );
  });

  it("clears search selection without writing chat naming", async () => {
    const fetchSpy = jest
      .spyOn(global, "fetch")
      .mockResolvedValue(new Response(null, { status: 204 }));
    await deleteDefaultSearchSelectionModel();
    expect(fetchSpy).toHaveBeenCalledTimes(1);
    expect(fetchSpy).toHaveBeenCalledWith(
      "/api/admin/llm/default-search-selection",
      {
        method: "DELETE",
      }
    );
  });

  it.each([
    ["saving", () => setDefaultSearchSelectionModel(8, "search-mini")],
    ["clearing", deleteDefaultSearchSelectionModel],
  ])("reports API errors while %s", async (_action, mutateDefault) => {
    jest.spyOn(global, "fetch").mockResolvedValue(
      new Response(JSON.stringify({ detail: "Provider is unavailable" }), {
        status: 400,
        headers: { "Content-Type": "application/json" },
      })
    );
    await expect(mutateDefault()).rejects.toThrow("Provider is unavailable");
  });
});

describe("Azure deployments fetch", () => {
  afterEach(() => {
    jest.restoreAllMocks();
  });

  it("keeps each deployment's base model and flags image deployments", async () => {
    jest.spyOn(global, "fetch").mockResolvedValue(
      new Response(
        JSON.stringify([
          {
            name: "gpt-5-test",
            display_name: "gpt-5-test",
            max_input_tokens: null,
            supports_image_input: true,
            supports_reasoning: true,
            base_model: "gpt-5",
            supports_image_generation: false,
          },
          {
            name: "gpt-image-1",
            display_name: "gpt-image-1",
            max_input_tokens: null,
            supports_image_input: false,
            supports_reasoning: false,
            base_model: "gpt-image-1",
            supports_image_generation: true,
          },
        ]),
        { status: 200 }
      )
    );

    const { models } = await fetchAzureModels({
      api_base: "https://my-resource.services.ai.azure.com",
      api_key: "key",
    });

    expect(
      models.map((m) => [m.name, m.base_model, m.supports_image_generation])
    ).toEqual([
      ["gpt-5-test", "gpt-5", false],
      ["gpt-image-1", "gpt-image-1", true],
    ]);
  });
});
