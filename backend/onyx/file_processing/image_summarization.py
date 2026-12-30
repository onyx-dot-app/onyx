import base64
import math
from io import BytesIO

from PIL import Image, ImageOps

from onyx.configs.app_configs import (
    IMAGE_SUMMARIZATION_SYSTEM_PROMPT,
    IMAGE_SUMMARIZATION_USER_PROMPT,
)
from onyx.configs.chat_configs import IMAGE_SUMMARIZATION_TIMEOUT
from onyx.llm.interfaces import LLM, GenerationContext
from onyx.llm.models import (
    ContentPart,
    GenerationRequest,
    ImageContentPart,
    ImageUrlDetail,
    Message,
    SystemMessage,
    TextContentPart,
    UserMessage,
)
from onyx.server.metrics.image_processing import track_image_summarization
from onyx.tracing.flows import LLMFlow
from onyx.tracing.framework.traces import TraceContentMode
from onyx.utils.b64 import get_image_type_from_bytes
from onyx.utils.logger import setup_logger

logger = setup_logger()

# Base64 grows an image by a third, and Anthropic rejects encoded images over
# 5 MB, so anything larger than this is shrunk before it is sent.
RESIZE_ABOVE_BYTES = 3 * 1024 * 1024
_RESIZED_MAX_DIMENSION_PX = 1024
_WHITE = (255, 255, 255)
_DARK = (32, 32, 32)
# An image is light when nearly none of its visible pixels is darker than this.
_LIGHT_FROM = 160
_MAX_DARK_SHARE = 0.005


class UnsupportedImageFormatError(ValueError):
    """Raised when an image uses a MIME type unsupported by the summarization flow."""


def prepare_image_bytes(image_data: bytes) -> str:
    """Shrink the image if it is too large to send, then encode it as a base64
    data URL."""
    image_data = _resize_image_if_needed(image_data)

    # encode image (base64)
    encoded_image = _encode_image_for_llm_prompt(image_data)

    return encoded_image


@track_image_summarization
def summarize_image_pipeline(
    llm: LLM,
    image_data: bytes,
    query: str | None = None,
    system_prompt: str | None = None,
) -> str:
    """Summarize an image with the vision LLM, shrinking it first if it is too
    large to send."""
    encoded_image = prepare_image_bytes(image_data)

    summary = _summarize_image(
        encoded_image,
        llm,
        query,
        system_prompt,
    )

    return summary


def summarize_image_with_error_handling(
    llm: LLM | None,
    image_data: bytes,
    context_name: str,
    system_prompt: str = IMAGE_SUMMARIZATION_SYSTEM_PROMPT,
    user_prompt_template: str = IMAGE_SUMMARIZATION_USER_PROMPT,
) -> str | None:
    """Wrapper function that handles error cases and configuration consistently.

    Args:
        llm: The LLM with vision capabilities to use for summarization
        image_data: The raw image bytes
        context_name: Name or title of the image for context
        system_prompt: System prompt to use for the LLM
        user_prompt_template: User prompt to use (without title)

    Returns:
        The image summary text, or None if summarization failed or is disabled
    """
    if llm is None:
        return None

    # Prepend the image filename to the user prompt
    user_prompt = (
        f"The image has the file name '{context_name}'.\n{user_prompt_template}"
    )
    try:
        return summarize_image_pipeline(llm, image_data, user_prompt, system_prompt)
    except UnsupportedImageFormatError:
        magic_hex = image_data[:8].hex() if image_data else "empty"
        logger.info(
            "Skipping image summarization due to unsupported MIME type "
            "for %s (magic_bytes=%s, size=%d bytes)",
            context_name,
            magic_hex,
            len(image_data),
        )
        return None


def _summarize_image(
    encoded_image: str,
    llm: LLM,
    query: str | None = None,
    system_prompt: str | None = None,
) -> str:
    """Use default LLM (if it is multimodal) to generate a summary of an image."""

    messages: list[Message] = []

    if system_prompt:
        messages.append(SystemMessage(content=system_prompt))

    content: list[ContentPart] = []
    if query:
        content.append(TextContentPart(text=query))
    content.append(ImageContentPart(image_url=ImageUrlDetail(url=encoded_image)))

    messages.append(
        UserMessage(
            content=content,
        ),
    )

    try:
        response = llm.invoke(
            GenerationRequest(messages=messages),
            context=GenerationContext(
                flow=LLMFlow.IMAGE_SUMMARIZATION,
                content_mode=TraceContentMode.METADATA_ONLY,
                total_timeout_s=IMAGE_SUMMARIZATION_TIMEOUT,
            ),
        )
        return response.text

    except Exception as e:
        # Extract structured details from LiteLLM exceptions when available,
        # rather than dumping the full messages payload (which contains base64
        # image data and produces enormous, unreadable error logs).
        str_e = str(e)
        if len(str_e) > 512:
            str_e = str_e[:512] + "... (truncated)"
        parts = [f"Summarization failed: {type(e).__name__}: {str_e}"]
        status_code = getattr(e, "status_code", None)  # ods: ignore[getattr]
        llm_provider = getattr(e, "llm_provider", None)  # ods: ignore[getattr]
        model = getattr(e, "model", None)  # ods: ignore[getattr]
        if status_code is not None:
            parts.append(f"status_code={status_code}")
        if llm_provider is not None:
            parts.append(f"llm_provider={llm_provider}")
        if model is not None:
            parts.append(f"model={model}")
        raise ValueError(" | ".join(parts)) from e


def _encode_image_for_llm_prompt(image_data: bytes) -> str:
    """Prepare a data URL with the correct MIME type for the LLM message."""
    try:
        mime_type = get_image_type_from_bytes(image_data)
    except ValueError as exc:
        raise UnsupportedImageFormatError(
            "Unsupported image format for summarization"
        ) from exc

    base64_encoded_data = base64.b64encode(image_data).decode("utf-8")

    return f"data:{mime_type};base64,{base64_encoded_data}"


def _resize_image_if_needed(image_data: bytes) -> bytes:
    """Return the image as a JPEG of at most 1024 px per side when it is over
    the send limit, otherwise unchanged."""
    if len(image_data) <= RESIZE_ABOVE_BYTES:
        return image_data
    return downscaled_jpeg(image_data, _RESIZED_MAX_DIMENSION_PX)


def downscaled_jpeg(
    image_data: bytes,
    max_side_px: int,
    max_pixels: int | None = None,
    comment: str = "",
) -> bytes:
    """The image as a JPEG of at most `max_side_px` per side and `max_pixels`
    in all, with `comment` in its header."""
    with Image.open(BytesIO(image_data)) as img:
        size = fitted_size(img.size, max_side_px, max_pixels)
        # A JPEG is decoded at a reduced scale, so a large photo never loads at
        # full size. Other formats ignore this.
        img.draft(img.mode, size)
        # The saved JPEG drops the EXIF orientation tag, so the rotation is
        # applied to the pixels first.
        ImageOps.exif_transpose(img, in_place=True)
        # Pillow resizes palette and 1-bit images without smoothing, which
        # breaks small text, so they get their colours first.
        image = (
            _to_jpeg_compatible(img)
            if img.mode in ("P", "PA", "1") or img.mode.startswith("I;16")
            else img
        )
        image.thumbnail((max(size), max(size)), Image.Resampling.LANCZOS)
        output = BytesIO()
        _to_jpeg_compatible(image).save(
            output, format="JPEG", quality=85, comment=comment
        )
        return output.getvalue()


def fitted_size(
    size: tuple[int, int], max_side_px: int, max_pixels: int | None
) -> tuple[int, int]:
    """`size`, scaled down to at most `max_side_px` per side and `max_pixels`."""
    width, height = size
    scale = min(
        1.0,
        max_side_px / max(size),
        math.sqrt(max_pixels / (width * height)) if max_pixels else 1.0,
    )
    return max(1, int(width * scale)), max(1, int(height * scale))


def _to_jpeg_compatible(img: Image.Image) -> Image.Image:
    """JPEG stores only RGB or greyscale, so transparent and palette images are
    flattened onto white, or onto a dark colour when what they show is light:
    white text on a transparent background would disappear. An RGB or greyscale
    PNG can still mark one colour as transparent, so that is flattened too."""
    if img.mode in ("RGB", "L") and "transparency" not in img.info:
        return img
    if img.mode.startswith("I;16"):
        # A plain conversion clips a 16-bit greyscale image to white.
        transparent = img.info.get("transparency")
        img = img.convert("I").point(lambda value: value * (1 / 256)).convert("L")
        if transparent is None:
            return img
        img.info["transparency"] = transparent // 256
    rgba = img.convert("RGBA")
    alpha = rgba.getchannel("A")
    shown = rgba.convert("L").histogram(mask=alpha)
    light = sum(shown[:_LIGHT_FROM]) < sum(shown) * _MAX_DARK_SHARE
    flattened = Image.new("RGB", rgba.size, _DARK if light else _WHITE)
    flattened.paste(rgba, mask=alpha)
    return flattened
