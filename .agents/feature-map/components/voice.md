# Voice

> Speech-to-text (STT) and text-to-speech (TTS) for chat, through STT and TTS
> models of voice providers (`llm_provider` rows with the voice purpose), with
> one default model for each direction.

**Verified against:** `73e0ae3c31` (2026-10-28)
**Edition:** CE

---

## User experience

- **A user** presses the microphone, speaks, and the text appears in the message
  box. With auto-send on, the message sends when they stop talking. A
  transcribed message is an ordinary chat message.
- **A user** can have a reply read aloud while it streams. The text appears in
  step with the audio. They can set auto-playback and playback speed.
  With no text-to-speech model set, a reply's read-aloud button stays in its
  toolbar, off. Its tooltip, and the mic's with no speech-to-text model, is
  the shared no-models text (`useNoModelsTooltip` in `web/src/lib/common/hooks.ts`):
  the link to AI Providers for someone who manages the providers, else "Ask
  your admin". The voice status (`useVoiceStatus`) is read again after a change
  to the providers or the defaults (`refreshLlmProviderCaches`).
- **An admin** connects a voice provider from the Voice group on AI Providers
  (`/admin/ai-providers`): OpenAI, Azure Speech, ElevenLabs or Zoom. Each card
  opens the provider's voice modal, which tests the credentials and lists
  only voice models. A voice provider is its own row: OpenAI voice (Whisper &
  TTS) is a separate provider from OpenAI chat, with its own name, key and
  delete. A provider with a ticked TTS model shows a Voice select. A connected
  provider is an ordinary card under Available Providers, with Default STT and
  Default TTS tags, and opens its voice modal. The first model saved for a direction becomes its default; the Speech
  to Text Model and Text to Speech Model rows on Default Models
  (`/admin/default-models`) change it, or pick No Default. A save or delete
  that drops a default's model asks for a replacement. Voice providers need
  `MANAGE_LLMS`, as every other provider. `/admin/voice` redirects to AI
  Providers.
- **With no active provider**, the microphone and read-aloud controls do not
  appear. Nothing fails in the middle of a chat.
- **When it fails**, the user sees an error for that one action. A provider
  that limits concurrent sessions (Zoom) returns a rate-limit error when the
  user or tenant is at its limit. A failed streaming transcription shows one
  generic message, so provider detail does not reach the client.
- **An admin who uses Zoom** connects Zoom Scribe from the Voice group (key,
  secret, the Scribe model and the spoken language) and Zoom Decisions from the
  Decisions group (key, secret and the decision models). They are two
  providers; the admin enters the key and secret in each.
- **An API caller** can send one audio upload to `POST /voice/transcribe` and
  get text back, or send text to `POST /voice/synthesize` and get audio.

---

## Scope

This component owns the voice provider interface and its implementations, the
user and WebSocket voice APIs, voice session admission, the voice settings
fields of the provider modals, and the chat-side recording and read-aloud code.

Its neighbours own:
- [[llm-providers]]: the provider and model storage, the admin provider API
  (save, test, voices, defaults), the provider modals, the decision client and
  the provider listing cache.
- [[core-chat-loop]]: what happens to a transcribed message after the user
  sends it.
- [[observability]]: the `LLMFlow.STT` and `LLMFlow.TTS` tags that every
  provider call carries through `traced_llm_call`.
- [[chat-frontend]]: the message box and the chat page that host the voice
  controls.

---

## Architecture

**Provider interface.** `voice/interface.py:VoiceProviderInterface` requires
`transcribe`, `synthesize_stream`, credential validation, and the voice and
model listings. Streaming STT, streaming TTS, a session policy and a target
URI are optional capabilities. `voice/factory.py:get_voice_provider` takes an
`llm_provider` and the STT / TTS model names, and maps the provider type to a
class in `voice/providers/`. It sends each name as its catalog id
(`llm/model_catalog.py:voice_model_id`), without a `provider/` prefix. `voice/interface.py:VOICE_TO_LLM_PROVIDER_TYPE`
maps the voice types (`openai`, `azure`, `elevenlabs`, `zoom`) to
`llm_provider.provider` (`openai`, `azure_speech`, `elevenlabs`, `zoom_ai`).

**Storage.** A voice provider is an `llm_provider` with the `VOICE` purpose
([[llm-providers]]): `azure_speech`, `elevenlabs`, `openai` or `zoom_ai`. It
holds only voice models. Voice models are
`model_configuration` rows with an `STT` or `TTS` `llm_model_flow`, selected
with `is_enabled`. The defaults are the `STT` and `TTS` rows of `model_role`.
Voice settings (`language`, `stt_languages`, `speech_region`, `default_voice`)
are in `llm_provider.voice_config`, not in `custom_config`, which goes to
LiteLLM. A stored `speech_region` wins over the region in the Azure
endpoint, so the modal drops it when the endpoint changes
(`web/src/sections/modals/languageModels/voice.tsx:toVoiceRequestValues`). Zoom's secret is in the encrypted `llm_provider.api_secret`.

**Admin API.** Voice providers save, test and list voices through the LLM
provider API ([[llm-providers]]). `server/manage/llm/api.py:test_llm_configuration`
validates a voice-only provider, or a voice model, with
`_test_voice_connection`, which builds the client from
`voice/factory.py:build_transient_voice_provider`. `GET
/admin/llm/provider/{id}/voices` and `GET /admin/llm/voices?provider_type=`
list the voices for the Voice select. The web fields are in
`web/src/sections/modals/languageModels/voice.tsx`, and
`web/src/sections/modals/languageModels/VoiceProviderModal.tsx` is the voice modal of every voice type.

**STT path.**
```
useVoiceRecorder -> POST /voice/ws-token (60 s, single use, 10 per minute)
  -> WS /voice/transcribe/stream?token=...            websocket_api.py:websocket_transcribe
       provider streams?  yes -> create_streaming_transcriber, forward TranscriptResult
                          no  -> ChunkedTranscriber: provider.transcribe per window
       native stream fails -> chunked fallback over the buffered audio, unless
                              VOICE_DISABLE_STREAMING_FALLBACK or not allows_streaming_stt_fallback()
API callers only: POST /voice/transcribe (one upload, size cap)   user_api.py:transcribe_audio
```
`VOICE_DISABLE_STREAMING_STT` forces the chunked path. `is_vad_end` in a
`TranscriptResult` drives auto-send. `ChunkedTranscriber` never sends a silent
PCM window, because STT models invent text for silence instead of returning
nothing.

**TTS path.** For auto-playback, `VoiceModeProvider` streams over
`WS /voice/synthesize/stream` as reply text arrives, so audio starts before the
reply ends. If native streaming fails, the socket falls back to chunked
synthesis. The read-aloud button on a finished message (`hooks/useVoicePlayback.ts`)
uses `POST /voice/synthesize`. Markdown is stripped on the client for the
WebSocket (`lib/voice/utils.ts:stripMarkdownForTTS`) and on the server for REST
(`server/manage/voice/text_utils.py:strip_markdown_for_tts`). Change both
together.

**Session admission.** A provider with a `session_policy()` (Zoom) runs every
transcription, REST or WebSocket, under `redis/redis_pool.py:acquire_voice_session`,
which caps concurrent sessions for each user and tenant. A REST upload opens a
live provider session too, so it takes a slot.

**Zoom.** A `zoom_ai` voice row holds a key, a secret and the Scribe model.
`server/manage/llm/api.py:_validate_zoom_provider` requires a key and a secret
and refuses an API base or custom config. Zoom Decisions is a separate
`zoom_ai` decision row with its own key and secret ([[llm-providers]]).

---

## Contracts and traps

1. `audio-never-stored` **Audio is never stored, on purpose.**
   `server/manage/voice/user_api.py:transcribe_audio` reads the upload into
   memory and returns only text. `synthesize_speech` streams provider audio to
   the client and keeps no copy. The only stored result is the transcript,
   after the user sends it as a chat message. A change that writes audio to the
   file store or a log breaks a privacy property. It needs a retention decision.
2. `rest-synthesize-first-chunk` **The REST synthesize endpoint pulls the first
   chunk before it responds.** `server/manage/voice/user_api.py:synthesize_speech`
   awaits the first audio chunk, so a provider rejection becomes an HTTP error,
   not a broken 200 audio stream. Keep this order. The REST error carries the
   provider's message, extracted by `_extract_provider_error`.
3. `stream-failure-sanitized` **Streaming STT failures use one sanitized
   string.** Providers report a failed streaming transcription with
   `voice/interface.py:STREAM_FAILED_ERROR`, and the WebSocket sends only that
   string. A new provider must do the same, so provider detail stays on the
   server.
4. `voice-config-no-credentials` **`voice_config` must not hold credentials.**
   `server/manage/llm/models.py:reject_voice_config_credentials` raises
   `VALIDATION_ERROR` when any nested key is `api_key` or `api_secret`.
   `voice_config_to_view` also removes those keys from every response, so an
   old row cannot leak one. The key and secret live only in encrypted columns.
   Views mask the key and replace the secret with a placeholder.
5. `status-gates-controls` **`/voice/status` decides whether the controls
   appear.** `server/manage/voice/user_api.py:get_voice_status` reports a direction as enabled only when its default provider
   exists and has a key. STT and TTS defaults are separate `model_role` rows
   (`STT`, `TTS`), so a check for one says nothing about the other.
6. `voice-roles-need-flows` **A voice default needs an enabled model of its
   direction.** `db/llm.py:ROLE_REQUIREMENTS` gives the STT role the STT flow
   and the TTS role the TTS flow, and STT and TTS are in `_ENABLED_ROLES`. A
   save that disables or removes the model of a voice default fails unless the
   save's `default_changes` moves that default. The admin modals ask for it.
7. `session-limit-fails-fast` **A session limit fails fast.**
   `redis/redis_pool.py:VoiceSessionLimitExceeded` stops the session before the provider is called.
   REST returns `RATE_LIMITED`. The WebSocket sends an error frame. It is not a
   queue.
8. `zoom-own-credential` **Each Zoom row has its own credential.** The Zoom
   Scribe row and the Zoom Decisions row each hold a key and secret.
   `llm/decisions/factory.py:build_decision_client` signs a fresh token from the
   decision row's pair for each request, and the Zoom voice client signs its
   own from the voice row's. A save that leaves `api_secret_changed` false keeps
   the stored secret. Rotating or deleting one row leaves the other alone.
9. `voice-only-providers-hidden` **Voice stays out of chat surfaces.**
   `db/llm.py:voice_provider_clause` keeps voice rows out of
   every listing except the admin one, and
   `server/manage/llm/utils.py:filter_model_configurations` keeps voice models
   out of every view except the admin ones. On the web, `hasModelCapability`
   offers a voice model only to an `stt` or `tts` picker. Auto-mode syncs never
   remove or hide a voice model.
10. `first-model-takes-default` **The first voice model takes the default.**
    When a new provider is saved, `db/llm.py:_assign_unset_voice_roles__no_commit`
    gives an unset STT or TTS role to the provider's first enabled model of that
    direction, unless the save's `default_changes` sets the role. Edits of an
    existing provider never fill a role, so a cleared default stays cleared.
11. `legacy-voice-model-names` **Voice model names are the clients' ids.**
    Revision `c4addd9cad37` renamed the old admin UI's card ids
    (`azure-speech-stt`, `elevenlabs-tts`, `whisper`, ...) to the ids in
    `llm/model_catalog.py:VOICE_MODEL_CATALOG`. A new model name must match
    the client's `get_available_*_models`.
12. `waveform-tap-needs-running-context` **The live read-aloud waveform taps
    audio only while its context runs.** An `<audio>` element routed through
    an `AudioContext` plays only while that context runs, and a browser starts
    one only after a click or a key press. `web/src/lib/voice/levelMeter.ts:meterAudio`
    therefore taps an element only when the shared context already runs
    (started by `primeLevelMeter` on the first click or key); an untapped
    element plays as before and the waveform animates instead. Tapping
    without that check can make read-aloud silent.

---

---

## Decisions

- **Voice providers are LLM providers.** A provider can offer several models
  of a direction, and the defaults are ordinary roles.
- **A voice provider is its own row.** OpenAI voice and OpenAI chat, or Zoom
  Scribe and Zoom Decisions, are separate rows with separate keys. Revision
  `a466739e2e2a` split the rows that held both.

---

## Known issues

- **TTS errors are not sanitized.** The REST synthesize error returns the
  provider's own message. The TTS WebSocket sends the exception text when the
  provider cannot be built, or when native streaming fails and
  `VOICE_DISABLE_STREAMING_FALLBACK` is set. Only the STT stream uses
  [[#stream-failure-sanitized]].

---

## Dependencies

- [[observability]]: `traced_llm_call` with the STT and TTS flows.
- [[llm-providers]]: the `llm_provider`, `model_configuration` and `model_role`
  storage, the `zoom_ai` provider and the provider listing cache.

---

## Recipes

- `new-voice-provider` **A voice provider.** Copy `voice/providers/elevenlabs.py`; list the
  providers with `ls backend/onyx/voice/providers/`. Implement
  `VoiceProviderInterface`, add the class to `get_voice_provider` and the type
  to `VOICE_TO_LLM_PROVIDER_TYPE` and its voice purpose to
  `llm/capabilities.py:_TYPE_PURPOSES`, and add its models to
  `llm/model_catalog.py:VOICE_MODEL_CATALOG`. On the web, add a `PROVIDERS`
  entry with `voiceOnly` and `voice` settings in
  `web/src/lib/languageModels/constants.ts`, a modal on `VoiceProviderModal`,
  and the type to the Voice group in `web/src/views/admin/AIProvidersPage.tsx`. Wrap each call in
  `traced_llm_call`. Override `session_policy()` if the vendor caps concurrent
  sessions, and return `STREAM_FAILED_ERROR` on stream failures.
- `investigate-no-microphone` **Investigate "the microphone does not appear".** Call
  `GET /api/voice/status` as that user. A direction is off when no provider is
  the default for it, or the default has no key ([[#status-gates-controls]]).
- `investigate-zoom-rate-limit` **Investigate a Zoom rate-limit error.** The user or tenant holds its
  maximum number of live sessions ([[#session-limit-fails-fast]]). Before you
  suspect the vendor, count the members of the Redis sorted sets
  `voice_sessions:<scope>:tenant:<tenant_id>` and its `:user:<user_id>` key.
  Each member expires on its own, so a lost release frees its slot later.

---

## Verification

- Unit tests: `backend/tests/unit/onyx/voice/`,
  `backend/tests/unit/onyx/server/manage/voice/`, and the voice tests in
  `backend/tests/unit/onyx/db/` and `backend/tests/unit/onyx/redis/`.
- External dependency tests: `backend/tests/external_dependency_unit/voice/`.
- Playwright: `web/tests/e2e/admin/voice/`.
- By hand: connect OpenAI from the Voice group, tick Whisper and TTS-1 and save. Dictate a
  message, then play a reply. Set both rows on Default Models to No Default
  and confirm that both controls disappear. Connect Zoom Scribe from the Voice
  group and confirm that the Decisions group's Zoom card is not connected.
