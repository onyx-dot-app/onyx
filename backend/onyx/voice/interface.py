from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from typing import Any, Protocol

from pydantic import BaseModel

from onyx.llm.constants import LlmProviderNames

# Client-facing text for a failed streaming session. Providers must not put
# upstream error details in `TranscriptResult.error`.
STREAM_FAILED_ERROR = "Streaming transcription failed"


def normalize_provider_type(value: str) -> str:
    """Canonical provider_type used for dispatch, persistence and lookups."""
    return value.strip().lower()


# Voice provider type (the admin voice API's name) -> llm_provider.provider.
VOICE_TO_LLM_PROVIDER_TYPE: dict[str, str] = {
    "openai": LlmProviderNames.OPENAI.value,
    "azure": LlmProviderNames.AZURE_SPEECH.value,
    "elevenlabs": LlmProviderNames.ELEVENLABS.value,
    "zoom": LlmProviderNames.ZOOM_AI.value,
}
LLM_TO_VOICE_PROVIDER_TYPE: dict[str, str] = {
    llm_type: voice_type for voice_type, llm_type in VOICE_TO_LLM_PROVIDER_TYPE.items()
}

# The key in llm_provider.voice_config that holds the TTS default voice. The
# other keys are provider settings (e.g. language, stt_languages, speech_region).
DEFAULT_VOICE_KEY = "default_voice"


def llm_provider_type_for_voice(voice_provider_type: str) -> str:
    """The llm_provider.provider that stores a voice provider type."""
    llm_type = VOICE_TO_LLM_PROVIDER_TYPE.get(
        normalize_provider_type(voice_provider_type)
    )
    if llm_type is None:
        raise ValueError(f"Unsupported voice provider type: {voice_provider_type}")
    return llm_type


def voice_provider_type_for_llm(llm_provider_type: str) -> str | None:
    """The voice provider type of an llm_provider.provider, None if it has none."""
    return LLM_TO_VOICE_PROVIDER_TYPE.get(normalize_provider_type(llm_provider_type))


def voice_settings_from_config(
    voice_config: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """The provider settings in voice_config, without the default voice."""
    if voice_config is None:
        return None
    return {k: v for k, v in voice_config.items() if k != DEFAULT_VOICE_KEY}


def default_voice_from_config(voice_config: dict[str, Any] | None) -> str | None:
    value = (voice_config or {}).get(DEFAULT_VOICE_KEY)
    return value if isinstance(value, str) and value else None


def build_voice_config(
    settings: dict[str, Any] | None, default_voice: str | None
) -> dict[str, Any] | None:
    if settings is None and default_voice is None:
        return None
    config = {k: v for k, v in (settings or {}).items() if k != DEFAULT_VOICE_KEY}
    if default_voice:
        config[DEFAULT_VOICE_KEY] = default_voice
    return config


class TranscriptResult(BaseModel):
    """Result from streaming transcription."""

    text: str = ""
    """The accumulated transcript text."""

    is_vad_end: bool = False
    """True if VAD detected end of speech (silence). Use for auto-send."""

    error: str | None = None
    """Sanitized provider error, if the streaming session failed."""


class VoiceSessionPolicy(BaseModel):
    """Limits a provider imposes on every transcription session.

    Providers with an account-level concurrency quota return one from
    ``session_policy()``. The voice routes and Redis admission apply it without
    knowing which provider supplied it.
    """

    scope: str
    """Key namespace shared by every row of this provider family."""

    max_session_seconds: float
    """Hard cap for one session, including provider setup and teardown."""

    teardown_seconds: float
    """Reserved out of the cap so provider close cannot outlive the session."""

    tenant_concurrency_limit: int
    user_concurrency_limit: int
    limit_message: str
    timeout_message: str

    @property
    def handler_seconds(self) -> float:
        """Budget the route gives the transcription handler itself."""
        return self.max_session_seconds - self.teardown_seconds


class StreamingTranscriberProtocol(Protocol):
    """Protocol for streaming transcription sessions."""

    async def send_audio(self, chunk: bytes) -> None:
        """Send an audio chunk for transcription."""
        ...

    async def receive_transcript(self) -> TranscriptResult | None:
        """
        Receive next transcript update.

        Returns:
            TranscriptResult with accumulated text and VAD status, or None when stream ends.
        """
        ...

    async def close(self) -> str:
        """Close the session and return final transcript."""
        ...

    def reset_transcript(self) -> None:
        """Reset accumulated transcript. Call after auto-send to start fresh."""
        ...


class StreamingSynthesizerProtocol(Protocol):
    """Protocol for streaming TTS sessions (real-time text-to-speech)."""

    async def connect(self) -> None:
        """Establish connection to TTS provider."""
        ...

    async def send_text(self, text: str) -> None:
        """Send text to be synthesized."""
        ...

    async def receive_audio(self) -> bytes | None:
        """
        Receive next audio chunk.

        Returns:
            Audio bytes, or None when stream ends.
        """
        ...

    async def flush(self) -> None:
        """Signal end of text input and wait for pending audio."""
        ...

    async def close(self) -> None:
        """Close the session."""
        ...


class VoiceProviderInterface(ABC):
    """Abstract base class for voice providers (STT and TTS)."""

    @abstractmethod
    async def transcribe(self, audio_data: bytes, audio_format: str) -> str:
        """
        Convert audio to text (Speech-to-Text).

        Args:
            audio_data: Raw audio bytes
            audio_format: Audio format (e.g., "webm", "wav", "mp3")

        Returns:
            Transcribed text
        """

    @abstractmethod
    def synthesize_stream(
        self, text: str, voice: str | None = None, speed: float = 1.0
    ) -> AsyncIterator[bytes]:
        """
        Convert text to audio stream (Text-to-Speech).

        Streams audio chunks progressively for lower latency playback.

        Args:
            text: Text to convert to speech
            voice: Voice identifier (e.g., "alloy", "echo"), or None for default
            speed: Playback speed multiplier (0.25 to 4.0)

        Yields:
            Audio data chunks
        """

    @abstractmethod
    async def validate_credentials(self) -> None:
        """
        Validate that the provider credentials are correct by making a
        lightweight API call. Raises on failure.
        """

    @abstractmethod
    def get_available_voices(self) -> list[dict[str, str]]:
        """
        Get list of available voices for this provider.

        Returns:
            List of voice dictionaries with 'id' and 'name' keys
        """

    @abstractmethod
    def get_available_stt_models(self) -> list[dict[str, str]]:
        """
        Get list of available STT models for this provider.

        Returns:
            List of model dictionaries with 'id' and 'name' keys
        """

    @abstractmethod
    def get_available_tts_models(self) -> list[dict[str, str]]:
        """
        Get list of available TTS models for this provider.

        Returns:
            List of model dictionaries with 'id' and 'name' keys
        """

    def supports_streaming_stt(self) -> bool:
        """Returns True if this provider supports streaming STT."""
        return False

    def supports_streaming_tts(self) -> bool:
        """Returns True if this provider supports real-time streaming TTS."""
        return False

    def allows_streaming_stt_fallback(self) -> bool:
        """Returns True when native streaming STT failures may fall back to REST."""
        return True

    def session_policy(self) -> VoiceSessionPolicy | None:
        """Session admission and duration limits, or None when unconstrained."""
        return None

    def supports_target_uri(self) -> bool:
        """Returns True when the provider accepts a custom api_base / target URI."""
        return True

    async def create_streaming_transcriber(
        self, audio_format: str = "webm"
    ) -> StreamingTranscriberProtocol:
        """
        Create a streaming transcription session.

        Args:
            audio_format: Audio format being sent (e.g., "webm", "pcm16")

        Returns:
            A streaming transcriber that can send audio chunks and receive transcripts

        Raises:
            NotImplementedError: If streaming STT is not supported
        """
        raise NotImplementedError("Streaming STT not supported by this provider")

    async def create_streaming_synthesizer(
        self, voice: str | None = None, speed: float = 1.0
    ) -> "StreamingSynthesizerProtocol":
        """
        Create a streaming TTS session for real-time audio synthesis.

        Args:
            voice: Voice identifier
            speed: Playback speed multiplier

        Returns:
            A streaming synthesizer that can send text and receive audio chunks

        Raises:
            NotImplementedError: If streaming TTS is not supported
        """
        raise NotImplementedError("Streaming TTS not supported by this provider")
