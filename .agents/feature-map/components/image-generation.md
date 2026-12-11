# Image Generation

> Turns a prompt, and optional reference images, into an image through one
> admin-chosen provider. It serves the `generate_image` chat tool and a
> standalone endpoint that the CLI uses.

**Verified against:** `6bac4e012f` (2026-10-29)
**Edition:** CE. EE tenant provisioning selects `gpt-image-2.5-flare` on the
OpenAI provider it makes from the deployment's `OPENAI_DEFAULT_API_KEY` when
`AUTO_PROVISION_DEFAULT_LLM_PROVIDERS` is on, which makes it the default
(`ee/onyx/server/tenants/provisioning.py`).

---

## User experience

- **An end user** asks for an image in chat. A progress indicator shows, then
  the image appears in the answer. The user can ask for changes to an image
  they attached or to one that the assistant made, and the model uses it as a
  reference. After an image call, the assistant can continue with other tools
  or generate another image before answering. Each generated image appears
  once, inline right after the step that made it, in stream order. With code mode on, a program can generate
  images too, and they show the same way.
- **An admin** selects image models on the AI Providers page
  (`/admin/ai-providers`) and picks the default on Default Models (`/admin/default-models`).
  An image model is a `ModelConfiguration` row of an LLM provider, like a chat
  model: `is_enabled` is its selection and the IMAGE_GENERATION flow its
  capability. A provider's modal lists its recommended catalog image models
  and any saved image models in its Models list, after the chat models, each
  with an Image tag. A new provider's modal reads them from
  `/admin/image-generation/catalog/{provider}`. A click stages
  the change in the form (`image_model_changes`); Update sends the staged
  models with the provider as `image_models` (`is_enabled` by name), and one
  transaction saves both (`sections/modals/languageModels/svc.ts:submitProvider`,
  [[llm-providers]] "One save"). A deselected model keeps its row, disabled.
  When no default is set, the first model selected becomes the default. A save
  that deselects the default asks which model takes over
  (`sections/modals/languageModels/defaults.tsx`); the backend refuses to disable
  it otherwise, as for every role in `_ENABLED_ROLES`. The page's "Image
  Model" select lists the selected image models and sets the
  IMAGE_GENERATION role through `POST /admin/llm/defaults`; **Disable Image Generation**
  clears it and turns image generation off. Any chat provider can serve image models.
  The default image model follows its provider's access: the tool and
  `POST /image-generation/generate` check it with
  `db/llm.py:can_user_generate_images`, the rule a chat model
  uses, so a user outside a private provider's groups, or an agent outside its
  agent list, cannot generate images. Providers that older versions made for
  one image model with its own key ("Image Gen - …") are ordinary listed
  providers since migration `a4c7e1f93b20`.
- **With no default image model**, the model is not offered the tool. The user sees
  no error. A complete model with a rejected key passes this check and fails
  when the tool runs, with an error that the user can see.
- **An API caller**, such as `onyx-cli image` inside a chat sandbox, calls
  `POST /image-generation/generate`. It gets a 404 when no provider is set up,
  and a 429 when too many generations wait.

---

## Scope

This component owns the provider classes and the default image model
resolver, `ImageGenerationTool`, the image listing and test endpoints, the
Default Image Model setting, and the standalone endpoint.

It does not own:
- Credential storage, model rows and roles. An image model is a
  `ModelConfiguration` of an `LLMProvider`, and the default is the
  IMAGE_GENERATION row of `model_role`, which [[llm-providers]] owns.
- File storage and the session stamp on generated images
  ([[file-store-and-user-files]]).
- How the timeline and the answer show the images ([[chat-frontend]]).
- The chat cycle and its tool-call limit ([[core-chat-loop]]).
- The built-in `image-generation` skill, which calls the CLI ([[skills]]). The
  skill is offered only when `is_image_generation_configured` is true.

---

## Architecture

```
admin page -> /admin/image-generation/llm-providers   providers + image models, with is_enabled
            -> /admin/image-generation/catalog/{p}    catalog image models for a new provider
            -> PUT /admin/llm/provider (image_models) select or deselect, by is_enabled
            -> POST /admin/llm/defaults               the IMAGE_GENERATION role
chat turn
  ImageGenerationTool.is_available               generation.py:is_image_generation_configured
  tool_constructor.py                            fetch_default_image_model -> resolve_image_model
  ImageGenerationTool._run
    ImageGenerationArguments                     strip and dedupe reference IDs
    _resolve_reference_image_file_ids            cap, reject if unsupported
    worker thread: generate_images_with_provider tool thread polls for cancellation,
                                                 then waits for started provider calls
    save_files(base64, chat_session_id)          -> FinalImageGenerationResponse details
  chat/renderer.py:ToolRenderer                  ImageGenerationToolStart, then
                                                 ImageGenerationFinal from the details
standalone
  POST /image-generation/generate                _authorize_image_model: 404 or 403
    _GenerationRun in a bounded pool             generates with the model it authorized;
                                                 whitespace keepalives, then one JSON body
```

**Providers.** `image_gen/factory.py:PROVIDERS` maps OpenAI, Azure and Vertex
AI to dedicated `ImageGenerationProvider` subclasses. Every other provider uses
`image_gen/providers/litellm_img_gen.py:LiteLLMImageGenerationProvider`, which
calls `litellm.image_generation` and `litellm.image_edit` with the LLM
provider's key, base URL and custom config. Each class checks that its credentials are
complete (`validate_credentials`) and states whether it accepts reference
images. OpenAI and Azure use LiteLLM, and Vertex AI uses `genai.Client` for
edits. Every call is traced with `LLMFlow.IMAGE_GENERATION` or
`LLMFlow.IMAGE_EDIT` ([[observability]]).

**Model catalogue.** `llm/model_catalog.py:iter_image_generation_models` gives
the recommended models: catalog entries with an image mode and no deprecated
status, without supplement-only entries (upstream pruned them) or dated
snapshots that have an undated alias.
`GET /admin/image-generation/llm-providers` adds the dated snapshots and every
stored model of the provider for the unfiltered view. Each entry carries the
row's `model_configuration_id`, `is_enabled` and `supports_image_generation`
(the row has the IMAGE_GENERATION flow); the modal checks a row when both are
true (`web/src/lib/imageGeneration/utils.ts:isSelectedImageModel`). A saved
image model has the `IMAGE_GENERATION` flow. Chat model lists
(`server/manage/llm/utils.py:filter_model_configurations`) and the chat-side
provider listings skip an image-only row (the IMAGE_GENERATION flow and no
CHAT flow); a row that is both a chat and an image model stays in them. The default image model
select is on Default Models (`/admin/default-models`,
`web/src/lib/imageGeneration/components.tsx`). The provider modals are on AI
Providers (`/admin/ai-providers`): `web/src/sections/modals/languageModels/shared.tsx:ImageModelRows`
holds the image rows of each provider modal's Models list (`ModelSelectionField`).

**Deployment.** `image_gen/generation.py:image_deployment_name` sends an image
model to its provider's `deployment_name` only when the provider's
`deployment_serves_images` is set. Otherwise the deployment serves the
provider's chat model, and the image model goes to the deployment named like
the model. Migration `a4c7e1f93b20` sets the flag on each former
"Image Gen - …" provider, which keeps a legacy Azure image deployment working.
The provider save sets it (an update that omits it keeps it), and the Azure
modal's **Image Deployment** checkbox (`web/src/sections/modals/languageModels/AzureModal.tsx:ImageDeploymentField`)
sends it; the checkbox shows only for a Target URI that names a deployment.
With a resource endpoint, each Azure image deployment is its own image row:
`POST /admin/llm/azure/available-models` lists it, or Add Model classifies a
typed name with the catalog's mode lookup. The save's `image_models` entry
carries the deployment's `base_model`, stored on the row, and
`resolve_image_model` passes it on, so image options and pricing follow the
model behind the deployment.

**Standalone endpoint.** `server/features/image_generation/api.py:generate_image`
checks the default image model before it starts the stream. It then sends whitespace every
15 s, so that load balancers do not close an idle connection, and ends with one
JSON body: the images or an `{error_code, detail}` envelope. It returns base64
and saves no files. The caller needs `Permission.GENERATE_IMAGE`.

**Playground image limit.** On the playground, the chat image tool checks the
user's images for the whole trial before it generates
(`tools/tool_implementations/images/image_generation_tool.py:ImageGenerationTool._check_image_limit`).
It counts the image files the tool saved in the user's chat sessions. The
limit is soft on purpose: calls in one model step still run in parallel and
reserve nothing, so calls that start together all pass and a user can end a
few images over the limit. That is accepted so trial users see the tool make
several images at once. Deleting a chat does not give its images back: the
playground ignores the delete route's `hard_delete` parameter. A refusal becomes the tool's answer, so the model tells the
user. The standalone endpoint, which Craft uses through `onyx-cli image`, is
not limited: Craft has its own limits.

---

## Contracts and traps

1. `one-default-image-model-reader` **One function resolves the default image
   model.** `image_gen/generation.py:resolve_image_model` turns the
   IMAGE_GENERATION role's model (`db/image_generation.py:fetch_default_image_model`)
   into a provider, model and credentials. It serves the availability check,
   the standalone endpoint and `tools/tool_constructor.py`. A new credential
   field or provider rule goes there.
2. `configured-means-complete` **"Configured" means complete, not working.**
   `image_gen/generation.py:is_image_generation_configured` calls `validate_credentials`, which checks
   only that the fields are present. It does not call the provider. A wrong key
   shows the tool and fails at run time.
3. `image-ends-tool-phase` **Image generation does not end the tool phase.**
   `chat/agent.py:ChatFeature._prepare_step` keeps tools available after successful
   or failed image calls. The final cycle disables tool calls
   ([[core-chat-loop#stopping-tools]]). When reminders
   are on, a result with generated images adds `IMAGE_GEN_REMINDER` without
   replacing the agent's task prompt. The reminder allows continued work and
   tells the model not to link or embed the generated images.
4. `response-format-per-model` **`response_format` depends on the model.**
   `image_gen/generation.py:response_format_for_model` leaves it out for
   `gpt-image-*` models, which reject it, and asks for `b64_json` for the rest.
   `generate_images_with_provider` reads only `b64_json`, so a model that
   returns URLs fails with "No base64 image data".
5. `reference-image-checks` **Reference-image support is checked at two
   levels.**
   `tools/tool_implementations/images/image_generation_tool.py:ImageGenerationTool._resolve_reference_image_file_ids`
   rejects
   references when the provider does not support them, with a message that the
   model can act on. It cuts the list to `max_reference_images` without a
   message. Model-level limits, such as a model that cannot edit, are checked
   inside the provider's `generate_image`. They raise `ValueError`, which
   `ImageGenerationTool._generate_image` turns into a `ToolExecutionException`
   with an error packet that the user sees.
6. `image-default-stays-selected` **The default image model stays selected.**
   IMAGE_GENERATION is in `db/llm.py:_ENABLED_ROLES`: setting it selects the
   model, and a provider save that disables it fails unless the same save moves
   or clears the role (`db/llm.py:apply_image_model_changes__no_commit`).
7. `images-carry-session` **Generated images carry the chat session ID.** The
   tool passes `chat_session_id` to `save_files`, and
   `tools/tool_constructor.py:_require_chat_session_id` refuses to build the
   tool without it. See [[file-store-and-user-files]] for the access rule.
8. `frontend-packet-names` **Frontend packet names do not match the backend
   names.** The web enum calls the finished-image packet
   `IMAGE_GENERATION_TOOL_DELTA`, but its value is `"image_generation_final"`
   (`web/src/app/app/services/streamingModels.ts`). The model's prompt streams
   first as `tool_call_argument_delta` with `tool_type` `generate_image`, before
   the start packet. The renderer treats a call with no end as running. An empty final packet shows "No images
   generated"; a call that ends with no final packet (Stop, or an interrupted
   code mode program) shows as stopped. Match packets by their string value.
9. `one-image-per-chat-call` **The chat tool makes one image per call.**
   `ImageGenerationTool._generate_image` passes `n=1`. Only the standalone
   endpoint accepts `n`, up to `server/features/image_generation/api.py:_MAX_IMAGES`.
10. `standalone-errors-in-body` **The standalone endpoint reports late errors in
    the body, and early errors as HTTP status.** Older CLIs cannot read the
    in-body envelope, so "not configured" must stay a real 404 before the 200
    starts. After the 200 starts, a provider error, a timeout of
    `_MAX_STREAM_DURATION_S`, or a failed run arrives as an
    `{error_code, detail}` body with status 200. Clients must check for
    `error_code`. `X-Accel-Buffering: no` stops nginx from holding back the
    keepalives.

---

## Known issues

- **Reference images skip the file access check.**
  `ImageGenerationTool._load_reference_images` reads each file ID that the model
  passes with `file_store/utils.py:load_chat_file_by_id`, which does not check
  that the user can read the file. A file ID that reaches the model, for example
  through document text, can load another user's image.
- **The image heartbeat packet is not used.** `ImageGenerationToolHeartbeat`
  (`image_generation_heartbeat`) is defined in
  `server/query_and_chat/streaming_models.py`, but nothing emits it.

---

## Dependencies

- [[llm-providers]]: `LLMProvider` rows hold the encrypted credentials.
- [[tools-framework]]: the tool interface, `is_available` and construction.
- [[file-store-and-user-files]]: `save_files` and `load_chat_file_by_id`.
- [[streaming-protocol]]: the start and final packets.
- [[observability]]: `traced_llm_call` around each provider call.

---

## Recipes

- `model-for-existing-provider` **A model for an existing provider.** The model
  shows when the model catalog lists it with an image mode. Use the
  unfiltered view for a model that the catalog does not list yet. If
  its size or `response_format` rules differ, change
  `image_gen/generation.py:resolve_image_size` and `response_format_for_model`.
- `image-provider` **A provider.** Copy `image_gen/providers/azure_img_gen.py`. List the current
  providers in `PROVIDERS`. Subclass `image_gen/interfaces.py:ImageGenerationProvider`,
  add it to `ImageGenerationProviderName` and `PROVIDERS`, and set its
  reference-image properties. Its image models then show in the provider's
  edit modal. Check the default model reader ([[#one-default-image-model-reader]]).
- `investigate-image-tool-missing` **Investigate "the image tool is not offered" or a standalone 404.** Check
  that the IMAGE_GENERATION row of `model_role` names a model with the
  IMAGE_GENERATION flow and that its `LLMProvider` row exists.
  Then check that `validate_credentials` passes for that provider
  ([[#configured-means-complete]]). If the tool shows but every call fails, the
  key or the model is wrong; the user-visible error text comes from
  `ImageGenerationTool._generate_image`. The agent and per-message gates are in
  [[tools-framework#investigate-tool-not-called]].

---

## Verification

- Unit tests: `backend/tests/unit/onyx/image_gen/`, the image generation files
  in `backend/tests/unit/onyx/tools/`,
  `backend/tests/unit/onyx/server/features/image_generation/` and
  `backend/tests/unit/onyx/server/manage/image_generation/`.
- External dependency unit tests: `backend/tests/external_dependency_unit/tools/`.
- Integration: `backend/tests/integration/tests/image_generation/` and
  `backend/tests/integration/tests/tools/`.
- Playwright: none for the admin settings; `web/tests/e2e/admin/default-agent.spec.ts`
  covers the Image Generation tool toggle.
- By hand, set a default image model and ask for an image. Then remove the default:
  the next message must have no image tool call and no error.
