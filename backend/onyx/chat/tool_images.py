"""The images that tools returned, or that code mode programs showed, built
into each model request from the file IDs that the tool calls keep. Nothing
with the image bytes is saved, so each request decides from its own model and
route whether an image goes in, and where."""

import base64
import math
from collections.abc import Callable, Sequence
from functools import lru_cache
from io import BytesIO

from PIL import Image
from pydantic import BaseModel, ConfigDict

from onyx.agents.compaction import IMAGE_TOKEN_ESTIMATE
from onyx.file_processing.image_summarization import (
    RESIZE_ABOVE_BYTES,
    downscaled_jpeg,
)
from onyx.file_store.file_store import get_default_file_store
from onyx.llm.models import (
    ImageContentPart,
    ImageUrlDetail,
    TextContentPart,
    ToolResultMessage,
)
from onyx.prompts.chat_prompts import TOOL_IMAGE_LABEL, TOOL_IMAGE_MARKER
from onyx.tools.models import CustomToolCallSummary
from onyx.tools.tool_implementations.code_mode.models import CodeModeExecutionResult
from onyx.tools.tool_implementations.mcp.results import (
    MAX_MCP_IMAGE_BYTES,
    MAX_MCP_IMAGE_SIDE_PX,
    MAX_MCP_IMAGES_PER_REQUEST,
    MCP_IMAGE_EVICTION_STEP,
    is_image_file,
)
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()

# Formats that every provider takes as they are.
_SENT_FORMATS = {
    "PNG": "image/png",
    "JPEG": "image/jpeg",
    "GIF": "image/gif",
    "WEBP": "image/webp",
}
# Each request builds its images again, so the prepared images of recent
# requests are kept: more than one request holds. A data URL is at most about
# 4 MB (RESIZE_ABOVE_BYTES).
_CACHED_IMAGES = 16

NOT_SUPPORTED = "the current model does not take image input"
PROVIDER_REJECTED = "the model provider rejected image input"


class ToolImage(BaseModel):
    """An image that a tool call returned."""

    model_config = ConfigDict(frozen=True)

    tool_name: str
    file_id: str


class _Prepared(BaseModel):
    """The data URL of an image, or why the image is not sent."""

    model_config = ConfigDict(frozen=True)

    url: str | None = None
    reason: str | None = None


def tool_images(result: ToolResultMessage) -> list[ToolImage]:
    """The images of a tool result: the image files of a tool call, or the
    images that a code mode program showed with image(), in order. The files
    of the calls that a program made go in only when it shows them."""
    details = result.details
    file_ids = (
        [image.file_id for window in details.windows() for image in window.images]
        if isinstance(details, CodeModeExecutionResult)
        else [file.file_id for file in details.files or [] if is_image_file(file)]
        if isinstance(details, CustomToolCallSummary)
        else []
    )
    return [
        ToolImage(tool_name=result.tool_name, file_id=file_id) for file_id in file_ids
    ]


def capped_positions(counts: Sequence[int]) -> set[tuple[int, int]]:
    """The (group, image) positions that go in as images, where group `g` has
    `counts[g]` images in order. Above MAX_MCP_IMAGES_PER_REQUEST, the oldest
    images are left out in whole groups of MCP_IMAGE_EVICTION_STEP. A new image
    then changes an earlier message only once per step, and the provider's
    prompt cache of the earlier messages stays valid in between."""
    positions = [(group, n) for group, count in enumerate(counts) for n in range(count)]
    excess = len(positions) - MAX_MCP_IMAGES_PER_REQUEST
    left_out = (
        math.ceil(excess / MCP_IMAGE_EVICTION_STEP) * MCP_IMAGE_EVICTION_STEP
        if excess > 0
        else 0
    )
    return set(positions[left_out:])


def shown_positions(
    images: Sequence[Sequence[ToolImage]], max_bytes: int
) -> set[tuple[int, int]]:
    """The positions of `capped_positions` that also fit `max_bytes`. The oldest
    images leave in the same groups, and one by one when only one group is
    left, so that the newest image stays when it fits."""
    shown = sorted(capped_positions([len(group) for group in images]))
    sizes = [
        len(_prepare(images[group][image].file_id).url or "") for group, image in shown
    ]
    start = 0
    while sum(sizes[start:]) > max_bytes:
        left = len(shown) - start
        start += MCP_IMAGE_EVICTION_STEP if left > MCP_IMAGE_EVICTION_STEP else 1
    return set(shown[start:])


class ToolImageParts(BaseModel):
    """The content that shows the images of one tool result or one step, and
    its token estimate."""

    parts: list[TextContentPart | ImageContentPart]
    estimated_tokens: int


def tool_image_parts(
    images: Sequence[ToolImage],
    shown: Sequence[bool],
    *,
    supports_images: bool,
    token_counter: Callable[[str], int] | None,
) -> ToolImageParts:
    """A label and the image for each image. An image that is not shown
    (`shown`, the cap), cannot load or the model cannot take, becomes a marker
    line. Each image keeps its marker as the fallback text for a provider that
    rejects image input."""
    content: list[TextContentPart | ImageContentPart] = []
    image_count = 0
    for image, keep in zip(images, shown, strict=True):
        prepared = (
            _prepare(image.file_id)
            if keep and supports_images
            else _Prepared(
                reason=f"Onyx sends at most {MAX_MCP_IMAGES_PER_REQUEST} tool "
                "images in one request, and this image is one of the oldest"
                if supports_images
                else NOT_SUPPORTED
            )
        )
        if prepared.url is None:
            content.append(TextContentPart(text=_marker(image, prepared.reason)))
            continue
        content.append(
            TextContentPart(
                text=TOOL_IMAGE_LABEL.format(
                    tool_name=image.tool_name, file_id=image.file_id
                )
            )
        )
        content.append(
            ImageContentPart(
                image_url=ImageUrlDetail(url=prepared.url, detail=None),
                fallback_text=_marker(image, PROVIDER_REJECTED),
            )
        )
        image_count += 1
    text = "".join(part.text for part in content if isinstance(part, TextContentPart))
    text_tokens = (
        token_counter(text) if token_counter is not None else (len(text) + 3) // 4
    )
    return ToolImageParts(
        parts=content,
        estimated_tokens=text_tokens + image_count * IMAGE_TOKEN_ESTIMATE,
    )


def _marker(image: ToolImage, reason: str | None) -> str:
    return TOOL_IMAGE_MARKER.format(
        tool_name=image.tool_name, file_id=image.file_id, reason=reason
    )


def _prepare(file_id: str) -> _Prepared:
    try:
        return _prepared_image(get_current_tenant_id(), file_id)
    except Exception:
        # Not cached: the next request tries again.
        logger.warning("Could not load the tool image %s", file_id, exc_info=True)
        return _Prepared(reason="Onyx could not load it")


@lru_cache(maxsize=_CACHED_IMAGES)
def _prepared_image(tenant_id: str, file_id: str) -> _Prepared:  # noqa: ARG001
    """The image as a provider takes it. `tenant_id` keeps the cache entries of
    tenants apart. A file store error raises, so it is not cached."""
    file_store = get_default_file_store()
    too_large = _Prepared(
        reason=f"the image is larger than {MAX_MCP_IMAGE_BYTES // (1024 * 1024)} MB"
    )
    size = file_store.read_file_record(file_id).file_size
    if size is not None and size > MAX_MCP_IMAGE_BYTES:
        return too_large
    data = file_store.read_file(file_id, mode="b").read(MAX_MCP_IMAGE_BYTES + 1)
    if len(data) > MAX_MCP_IMAGE_BYTES:
        return too_large
    try:
        with Image.open(BytesIO(data)) as image:
            image.load()
            mime_type = _SENT_FORMATS.get(image.format or "")
            if (
                mime_type is None
                or max(image.size) > MAX_MCP_IMAGE_SIDE_PX
                or len(data) > RESIZE_ABOVE_BYTES
            ):
                data, mime_type = (
                    downscaled_jpeg(data, MAX_MCP_IMAGE_SIDE_PX),
                    "image/jpeg",
                )
    except Exception:
        logger.info("The tool image %s does not decode", file_id, exc_info=True)
        return _Prepared(reason="the file is not a valid image")
    return _Prepared(url=f"data:{mime_type};base64,{base64.b64encode(data).decode()}")
