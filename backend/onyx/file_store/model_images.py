"""The bytes of an attached image that go to a model.

Providers refuse images over a size, and a refused image stays in the chat's
history, so each later question fails too. An image over the limits of a
`ModelImageSize` therefore goes out as a reduced JPEG. The copy is stored next
to the file at the first use, so every turn sends the same bytes (the provider's
prompt cache needs that) and does the work once. The original is unchanged:
downloads, previews and tools read it.
"""

import threading
from io import BytesIO

from PIL import Image
from pydantic import BaseModel, ConfigDict

from onyx.configs.constants import FileOrigin
from onyx.db.file_record import FileRecordNotFoundError
from onyx.file_processing.image_summarization import (
    RESIZE_ABOVE_BYTES,
    downscaled_jpeg,
    fitted_size,
)
from onyx.file_store.constants import COMPACT_MODEL_IMAGE_PREFIX, MODEL_IMAGE_PREFIX
from onyx.file_store.file_store import get_default_file_store
from onyx.file_store.models import ChatLoadedFile, ModelImage
from onyx.utils.logger import setup_logger

logger = setup_logger()


class ModelImageSize(BaseModel):
    """An image within the `max_` limits goes out unchanged. Another one is
    reduced to `reduced_pixels`, or less until it fits `max_bytes`."""

    model_config = ConfigDict(frozen=True)

    prefix: str
    max_side_px: int
    max_pixels: int
    max_bytes: int
    reduced_pixels: int


# Claude and Bedrock refuse a side over 8,000 px, Bedrock refuses 3.75 MB, and
# OpenAI refuses about 30 megapixels. A 4K screenshot goes out unchanged.
# Claude itself reduces a side to at most 2,576 px. The limit is on the area,
# so a long phone screenshot stays wide enough to read.
STANDARD_MODEL_IMAGE = ModelImageSize(
    prefix=MODEL_IMAGE_PREFIX,
    max_side_px=8000,
    max_pixels=3840 * 2160,
    max_bytes=RESIZE_ABOVE_BYTES,
    reduced_pixels=2576 * 2576,
)
# For a request with many images: Claude refuses a side over 3,000 px there,
# and every provider limits the whole request.
COMPACT_MODEL_IMAGE = ModelImageSize(
    prefix=COMPACT_MODEL_IMAGE_PREFIX,
    max_side_px=3000,
    max_pixels=1568 * 1176,
    max_bytes=1024 * 1024,
    reduced_pixels=1568 * 1176,
)

# A decoded pixel takes 4 bytes. These bound the memory of the reductions that
# run at the same time in a process to about 450 MB.
_MAX_DECODED_PIXELS = 8000 * 8000
_LARGE_DECODE_PIXELS = 4096 * 4096
_REDUCTIONS = threading.BoundedSemaphore(4)
_LARGE_REDUCTION = threading.Lock()

_TOO_LARGE = ModelImage(
    problem=f"it has more than {_MAX_DECODED_PIXELS // 1_000_000} megapixels"
)
_NOT_READABLE = ModelImage(problem="the file is damaged or not a valid image")


def model_image(file: ChatLoadedFile, size: ModelImageSize) -> ModelImage:
    """What a model gets for `file`. The copies of the descriptor share the
    result, so the steps of a turn read and reduce it once."""

    def load() -> ModelImage:
        # The bytes of a small image, when they are here already, show that it
        # has no copy.
        if not file.content_loaded:
            stored = _stored_copy(file.file_id, size)
            if stored is not None:
                return ModelImage(content=stored)
        # Reading `content` fills in the descriptor, so a copy of it is read.
        return _fitted(file.file_id, file.model_copy().content, size)

    return file.model_images.get(size.prefix, load)


def store_model_image(file_id: str) -> None:
    """Reduce a new upload before its first question, which then does not wait
    for it. Not needed for a correct answer: `model_image` does the same."""
    content = get_default_file_store().read_file(file_id, mode="b").read()
    _fitted(file_id, content, STANDARD_MODEL_IMAGE)


def _fitted(file_id: str, content: bytes, size: ModelImageSize) -> ModelImage:
    """`content` when it is within the limits, else its stored copy, which is
    made when it does not exist."""
    try:
        with Image.open(BytesIO(content)) as image:
            if (
                max(image.size) <= size.max_side_px
                and image.width * image.height <= size.max_pixels
                and len(content) <= size.max_bytes
            ):
                return ModelImage(content=content)
            image.draft(
                image.mode,
                fitted_size(image.size, size.max_side_px, size.reduced_pixels),
            )
            decoded_pixels = image.width * image.height
    except Image.DecompressionBombError:
        return _TOO_LARGE
    except Exception:
        # Not an image that Pillow knows: the caller decides, as it did before.
        logger.info("The attached image %s has no readable header", file_id)
        return ModelImage(content=content)
    stored = _stored_copy(file_id, size)
    if stored is not None:
        return ModelImage(content=stored)
    if decoded_pixels > _MAX_DECODED_PIXELS:
        return _TOO_LARGE
    try:
        with _REDUCTIONS:
            if decoded_pixels > _LARGE_DECODE_PIXELS:
                with _LARGE_REDUCTION:
                    reduced = _reduce(content, size)
            else:
                reduced = _reduce(content, size)
    except Exception:
        logger.warning("Could not reduce the attached image %s", file_id, exc_info=True)
        return _NOT_READABLE
    _store_copy(file_id, reduced, size)
    return ModelImage(content=reduced)


def _reduce(content: bytes, size: ModelImageSize) -> bytes:
    pixels = size.reduced_pixels
    while True:
        reduced = downscaled_jpeg(content, size.max_side_px, pixels)
        if len(reduced) <= size.max_bytes:
            return reduced
        pixels //= 2


def _stored_copy(file_id: str, size: ModelImageSize) -> bytes | None:
    try:
        copy = get_default_file_store().read_file(f"{size.prefix}{file_id}", mode="b")
        return copy.read()
    except FileRecordNotFoundError:
        return None
    except Exception:
        logger.warning("Could not read the copy of image %s", file_id, exc_info=True)
        return None


def _store_copy(file_id: str, content: bytes, size: ModelImageSize) -> None:
    copy_id = f"{size.prefix}{file_id}"
    file_store = get_default_file_store()
    try:
        file_store.save_file(
            content=BytesIO(content),
            display_name=copy_id,
            file_origin=FileOrigin.MODEL_IMAGE_COPY,
            file_type="image/jpeg",
            file_id=copy_id,
        )
        try:
            file_store.read_file_record(file_id)
        except FileRecordNotFoundError:
            # The file was deleted meanwhile, so nothing would delete the copy.
            file_store.delete_file(copy_id, error_on_missing=False)
    except Exception:
        logger.warning("Could not store the copy of image %s", file_id, exc_info=True)
