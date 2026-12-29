import aiohttp
import httpx
from cohere.core.api_error import ApiError
from google.auth.exceptions import GoogleAuthError
from google.auth.exceptions import TimeoutError as GoogleTimeoutError
from google.auth.exceptions import TransportError as GoogleTransportError
from voyageai.error import APIConnectionError as VoyageConnectionError
from voyageai.error import RateLimitError as VoyageRateLimitError
from voyageai.error import Timeout as VoyageTimeout
from voyageai.error import VoyageError

from onyx.natural_language_processing.exceptions import ModelServerRateLimitError


def is_rate_limit_error(error: BaseException) -> bool:
    """Whether a provider refused the request because of its rate limit or quota."""
    import openai
    from google.genai import errors as genai_errors

    if isinstance(
        error,
        (
            ModelServerRateLimitError,
            openai.RateLimitError,
            VoyageRateLimitError,
        ),
    ):
        return True
    if isinstance(error, httpx.HTTPStatusError):
        return error.response.status_code == 429
    if isinstance(error, ApiError):
        return error.status_code == 429
    if isinstance(error, genai_errors.APIError):
        return error.code == 429
    return False


def provider_error_status(error: BaseException) -> int | None:
    """The HTTP status that a provider answered with, if the error reports one."""
    import openai
    from google.genai import errors as genai_errors

    if isinstance(error, (httpx.HTTPStatusError, openai.APIStatusError)):
        return error.response.status_code
    if isinstance(error, ApiError):
        return error.status_code
    if isinstance(error, genai_errors.APIError):
        return error.code
    if isinstance(error, VoyageError):
        return error.http_status
    return None


def is_quota_error(error: BaseException) -> bool:
    """Whether the account has no money left. OpenAI answers 429 for that too, but
    waiting does not help."""
    import openai

    return isinstance(error, openai.RateLimitError) and (
        error.code == "insufficient_quota" or "insufficient_quota" in str(error)
    )


def is_provider_connection_error(error: BaseException) -> bool:
    """Whether a provider, or the service that gives its access token, gave no
    answer. LiteLLM errors are OpenAI errors."""
    import openai

    if isinstance(error, GoogleAuthError):
        return error.retryable or isinstance(
            error, (GoogleTransportError, GoogleTimeoutError)
        )
    return isinstance(
        error,
        (
            # The Google client can use aiohttp.
            aiohttp.ClientConnectionError,
            httpx.TimeoutException,
            httpx.NetworkError,
            httpx.ProxyError,
            httpx.RemoteProtocolError,
            openai.APIConnectionError,
            VoyageConnectionError,
            VoyageTimeout,
        ),
    )
