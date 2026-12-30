"""Attached images that a provider would refuse still reach the model, in each
turn with the same bytes. `_provider` refuses what the providers document that
they refuse."""

import base64
import warnings
from collections import Counter
from io import BytesIO
from typing import IO, Any

import pytest
from PIL import Image, ImageDraw

from onyx.chat import prompt_formatting
from onyx.chat.models import PromptMetadata
from onyx.chat.prompt_formatting import prepare_model_messages
from onyx.configs.constants import FileOrigin
from onyx.db.file_record import FileRecordNotFoundError
from onyx.file_store import model_images
from onyx.file_store.constants import COMPACT_MODEL_IMAGE_PREFIX, MODEL_IMAGE_PREFIX
from onyx.file_store.models import ChatFileType, ChatLoadedFile
from onyx.llm.interfaces import LLMConfig
from onyx.llm.models import ImageContentPart, Message, TextContentPart, UserMessage

_MB = 1000 * 1000
_EXIF_ORIENTATION_TAG = 0x0112


class _FileStore:
    """The file store calls that the copies use, with the bytes in memory."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.reads: Counter[str] = Counter()

    def read_file(self, file_id: str, mode: str | None = None) -> IO[bytes]:  # noqa: ARG002
        self.reads[file_id] += 1
        return BytesIO(self.read_file_record(file_id))

    def read_file_record(self, file_id: str) -> bytes:
        if file_id not in self.files:
            raise FileRecordNotFoundError(file_id)
        return self.files[file_id]

    def save_file(
        self,
        content: IO[bytes],
        display_name: str,  # noqa: ARG002
        file_origin: FileOrigin,
        file_type: str,
        file_id: str,
    ) -> str:
        assert (file_origin, file_type) == (FileOrigin.MODEL_IMAGE_COPY, "image/jpeg")
        self.files[file_id] = content.read()
        return file_id

    def delete_file(self, file_id: str, error_on_missing: bool = True) -> None:
        assert not error_on_missing
        self.files.pop(file_id, None)


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> _FileStore:
    file_store = _FileStore()
    monkeypatch.setattr(model_images, "get_default_file_store", lambda: file_store)
    return file_store


def _picture(width: int, height: int, mode: str = "RGB") -> Image.Image:
    """Left half red, right half blue, with enough detail for a real size."""
    image = Image.effect_noise((width, height), 40).convert("RGB")
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, width // 2, height // 3), fill=(220, 20, 20))
    draw.rectangle((width // 2, 0, width, height // 3), fill=(20, 20, 220))
    return image.convert(mode)


def _encoded(image: Image.Image, image_format: str, **options: Any) -> bytes:
    buffer = BytesIO()
    image.save(buffer, format=image_format, **options)
    return buffer.getvalue()


def _attached(store: _FileStore, file_id: str, content: bytes) -> ChatLoadedFile:
    store.files.setdefault(file_id, content)
    return ChatLoadedFile.lazy_loaded(
        file_id=file_id,
        file_type=ChatFileType.IMAGE,
        filename=f"{file_id}.jpg",
        content_text=None,
        token_count=1000,
        loader=lambda: (
            store.read_file(file_id).read() if file_id in store.files else b""
        ),
    )


def _turn(*messages: list[ChatLoadedFile]) -> list[Message]:
    return [
        UserMessage(content="Look.", metadata=PromptMetadata(image_files=images))
        for images in messages
    ]


def _config(provider: str = "anthropic", model: str = "claude-opus-5-5") -> LLMConfig:
    return LLMConfig(
        model_provider=provider,
        model_name=model,
        temperature=0,
        max_input_tokens=200_000,
        supports_images=True,
    )


def _sent(messages: list[Message]) -> list[bytes]:
    return [
        base64.b64decode(part.image_url.url.partition(";base64,")[2])
        for message in messages
        if isinstance(message, UserMessage) and isinstance(message.content, list)
        for part in message.content
        if isinstance(part, ImageContentPart)
    ]


def _texts(messages: list[Message]) -> str:
    return "\n".join(message.text for message in messages)


def _provider(messages: list[Message], provider: str) -> list[Image.Image]:
    """The images that the provider reads, or an error as it returns one."""
    encoded = [base64.b64encode(data) for data in _sent(messages)]
    max_image, max_request = {
        "bedrock": (5 * _MB, 20 * _MB),
        "vertex_ai": (10 * _MB, 30 * _MB),
        "azure": (10 * _MB, 32 * _MB),
        "azure_ai": (10 * _MB, 32 * _MB),
        "anthropic": (10 * _MB, 128 * _MB),
        "openai": (512 * _MB, 512 * _MB),
    }[provider]
    if sum(map(len, encoded)) > max_request:
        raise ValueError("request_too_large")
    images = []
    for data in encoded:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", Image.DecompressionBombWarning)
            image = Image.open(BytesIO(base64.b64decode(data)))
        if len(data) > max_image:
            raise ValueError("image exceeds the maximum size")
        if provider == "openai":
            if -(-image.width // 32) * -(-image.height // 32) > 30_000:
                raise ValueError("image has too many patches")
        elif max(image.size) > (3000 if len(encoded) > 20 else 8000):
            raise ValueError("image dimensions exceed the maximum")
        images.append(image)
    if provider == "bedrock":
        for message in messages:
            assert len(_sent([message])) <= 20
    return images


@pytest.fixture(scope="module")
def photo_50_mp() -> bytes:
    exif = Image.Exif()
    exif[_EXIF_ORIENTATION_TAG] = 6
    photo = _encoded(_picture(8160, 6144), "JPEG", quality=92, exif=exif, subsampling=0)
    assert len(photo) > 7.5 * _MB
    return photo


@pytest.fixture(scope="module")
def photo_12_mp() -> bytes:
    return _encoded(_picture(4032, 3024), "JPEG", quality=90)


@pytest.mark.parametrize(
    "provider, model",
    [
        ("anthropic", "claude-opus-5-5"),
        ("bedrock", "claude-opus-5-5"),
        ("vertex_ai", "claude-opus-5-5"),
        ("azure", "claude-opus-5-5"),
        ("openai", "gpt-5.5"),
    ],
)
def test_a_large_photo_reaches_the_model_in_each_turn(
    store: _FileStore, photo_50_mp: bytes, provider: str, model: str
) -> None:
    config = _config(provider, model)
    first = prepare_model_messages(
        _turn([_attached(store, "photo", photo_50_mp)]), config
    )
    (image,) = _provider(first, provider)
    # Upright, as the EXIF tag of the photo says.
    assert image.height > image.width
    reads = store.reads["photo"]

    later = prepare_model_messages(
        [*_turn([_attached(store, "photo", photo_50_mp)]), *_turn([])], config
    )
    assert _sent(later) == _sent(first)
    assert store.reads["photo"] == reads, "a later turn read the original again"
    assert store.files["photo"] == photo_50_mp


def test_the_steps_of_a_turn_read_a_copy_once(
    store: _FileStore, photo_12_mp: bytes
) -> None:
    history = _turn([_attached(store, "photo", photo_12_mp)])
    sent = [_sent(prepare_model_messages(history, _config())) for _ in range(3)]
    assert sent[0] == sent[1] == sent[2]
    assert store.reads["photo"] == 1


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(_encoded(_picture(800, 600), "JPEG"), id="photo"),
        pytest.param(_encoded(_picture(800, 600, "RGBA"), "PNG"), id="transparent"),
        pytest.param(_encoded(_picture(800, 600), "WEBP"), id="webp"),
        pytest.param(
            _encoded(
                _picture(200, 100),
                "GIF",
                save_all=True,
                append_images=[_picture(200, 100)],
            ),
            id="animated gif",
        ),
        pytest.param(_encoded(_picture(800, 600, "CMYK"), "JPEG"), id="cmyk"),
        pytest.param(
            _encoded(Image.new("RGB", (3840, 2160), "white"), "PNG"),
            id="4K screenshot",
        ),
    ],
)
def test_an_image_within_the_limits_goes_out_unchanged(
    store: _FileStore, content: bytes
) -> None:
    messages = prepare_model_messages(
        _turn([_attached(store, "image", content)]), _config()
    )
    assert _sent(messages) == [content]
    assert list(store.files) == ["image"]


@pytest.mark.parametrize(
    "image_format, mode",
    [
        ("PNG", "RGB"),
        ("PNG", "RGBA"),
        ("PNG", "P"),
        ("PNG", "I;16"),
        ("PNG", "1"),
        ("JPEG", "CMYK"),
        ("JPEG", "L"),
        ("WEBP", "RGBA"),
        ("GIF", "P"),
    ],
)
def test_each_kind_of_large_image_becomes_readable(
    store: _FileStore, image_format: str, mode: str
) -> None:
    if mode == "I;16":
        picture = Image.linear_gradient("L").resize((4400, 2200))
        picture = picture.convert("I").point(lambda value: value * 257).convert(mode)
    else:
        picture = _picture(4400, 2200, mode)
    options: dict[str, Any] = (
        {"save_all": True, "append_images": [_picture(4400, 2200, "P")]}
        if image_format == "GIF"
        else {}
    )
    content = _encoded(picture, image_format, **options)
    messages = prepare_model_messages(
        _turn([_attached(store, "image", content)]), _config()
    )
    (image,) = _provider(messages, "anthropic")
    assert image.format == "JPEG"
    assert abs(image.width - 2 * image.height) <= 2
    if mode in ("RGB", "RGBA", "P", "CMYK"):
        red = image.convert("RGB").getpixel((image.width // 4, image.height // 6))
        blue = image.convert("RGB").getpixel((image.width * 3 // 4, image.height // 6))
        assert isinstance(red, tuple) and isinstance(blue, tuple)
        assert red[0] > 150 > red[2]
        assert blue[2] > 150 > blue[0]
    if mode == "I;16":
        grey = image.convert("L")
        top = grey.getpixel((10, 10))
        middle = grey.getpixel((10, grey.height // 2))
        assert isinstance(top, int) and isinstance(middle, int)
        assert top < 20 and 100 < middle < 156


def test_a_long_screenshot_stays_wide_enough_to_read(store: _FileStore) -> None:
    content = _encoded(_picture(1200, 12_000), "PNG")
    messages = prepare_model_messages(
        _turn([_attached(store, "long", content)]), _config("openai", "gpt-5.5")
    )
    (image,) = _provider(messages, "openai")
    assert image.width >= 700


@pytest.mark.parametrize("provider", ["anthropic", "bedrock", "vertex_ai", "azure"])
def test_25_photos_fit_the_request(
    store: _FileStore, photo_12_mp: bytes, provider: str
) -> None:
    photos = [_attached(store, f"photo{n}", photo_12_mp) for n in range(25)]
    # In 5 messages, so that the limit of Bedrock for one message does not apply.
    turns = _turn(*(photos[n : n + 5] for n in range(0, 25, 5)))
    messages = prepare_model_messages(turns, _config(provider))
    assert len(_provider(messages, provider)) == 25
    assert len(messages) == 5, "no image was left out, so there is no notice"


@pytest.mark.parametrize("provider", ["bedrock", "vertex_ai", "azure", "azure_ai"])
def test_a_few_images_just_below_the_limit_of_one_image_fit_the_request(
    store: _FileStore, provider: str
) -> None:
    """Each image goes out unchanged on its own, but 12 are over the request."""
    noise = Image.effect_noise((1800, 1500), 90)
    content = _encoded(noise, "PNG")
    assert 2 * _MB < len(content) < 3 * _MB
    turns = _turn(*([_attached(store, f"p{n}", content)] for n in range(12)))
    messages = prepare_model_messages(turns, _config(provider))
    assert len(_provider(messages, provider)) == 12


def test_too_many_photos_leave_out_the_oldest_in_groups(
    store: _FileStore, photo_12_mp: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _config("bedrock")
    copy = prepare_model_messages(
        _turn(*([_attached(store, f"p{n}", photo_12_mp)] for n in range(21))), config
    )
    copy_bytes = len(base64.b64encode(_sent(copy)[0]))
    # Room for 23 copies.
    monkeypatch.setattr(
        prompt_formatting, "_max_image_bytes", lambda _: 23 * copy_bytes
    )
    kept = {}
    for count in range(22, 30):
        turns = _turn(*([_attached(store, f"p{n}", photo_12_mp)] for n in range(count)))
        messages = prepare_model_messages(turns, config)
        kept[count] = len(_provider(messages, "bedrock"))
        dropped = count - kept[count]
        assert (f"{dropped} image(s)" in _texts(messages)) is (dropped > 0)
        assert _sent([messages[-2 if dropped else -1]]), "the newest photo is there"
    assert kept == {22: 22, 23: 23, 24: 19, 25: 20, 26: 21, 27: 22, 28: 23, 29: 19}


def test_bedrock_gets_at_most_20_images_in_a_message(store: _FileStore) -> None:
    content = _encoded(_picture(200, 100), "JPEG")
    images = [_attached(store, f"image{n}", content) for n in range(25)]
    messages = prepare_model_messages(_turn(images), _config("bedrock"))
    assert len(_provider(messages, "bedrock")) == 20
    assert "5 image(s)" in _texts(messages)
    assert len(_sent(prepare_model_messages(_turn(images), _config()))) == 25


@pytest.mark.parametrize(
    "size, content, problem",
    [
        ((9000, 9000), None, "more than 64 megapixels"),
        ((5000, 4000), 0.5, "damaged"),
    ],
)
def test_an_image_that_no_model_can_take_becomes_a_text(
    store: _FileStore,
    size: tuple[int, int],
    content: float | None,
    problem: str,
) -> None:
    data = _encoded(Image.new("L", size), "PNG")
    if content is not None:
        data = data[: int(len(data) * content)]
    messages = prepare_model_messages(_turn([_attached(store, "bad", data)]), _config())
    assert _sent(messages) == []
    assert problem in _texts(messages)
    assert "file_id: bad" in _texts(messages)


def test_a_deleted_photo_leaves_no_copy(store: _FileStore, photo_12_mp: bytes) -> None:
    photo = _attached(store, "photo", photo_12_mp)
    # Its bytes are read before the delete, the copy is stored after it.
    assert photo.model_copy().content
    del store.files["photo"]
    prepare_model_messages(_turn([photo]), _config())
    assert store.files == {}

    messages = prepare_model_messages(_turn([_attached(store, "gone", b"")]), _config())
    del store.files["gone"]
    assert _sent(messages) == []


def test_a_store_that_fails_does_not_stop_the_question(
    store: _FileStore, photo_12_mp: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_: object, **__: object) -> None:
        raise ConnectionError("storage is down")

    photo = _attached(store, "photo", photo_12_mp)
    assert photo.model_copy().content
    monkeypatch.setattr(store, "save_file", fail)
    monkeypatch.setattr(store, "read_file", fail)
    messages = prepare_model_messages(_turn([photo]), _config())
    assert len(_provider(messages, "anthropic")) == 1


def test_a_new_upload_is_reduced_before_its_first_question(
    store: _FileStore, photo_12_mp: bytes
) -> None:
    store.files.update(photo=photo_12_mp, small=_encoded(_picture(80, 60), "PNG"))
    model_images.store_model_image("photo")
    model_images.store_model_image("small")
    assert set(store.files) == {"photo", "small", f"{MODEL_IMAGE_PREFIX}photo"}
    store.reads.clear()
    prepare_model_messages(_turn([_attached(store, "photo", photo_12_mp)]), _config())
    assert store.reads["photo"] == 0
    assert f"{COMPACT_MODEL_IMAGE_PREFIX}photo" not in store.files


def test_a_format_that_no_provider_takes_is_left_out(store: _FileStore) -> None:
    """HEIC, as before: the upload refuses it, but an API client can name one."""
    heic = b"\x00\x00\x00\x18ftypheic" + bytes(5 * _MB)
    messages = prepare_model_messages(
        _turn([_attached(store, "photo", heic)]), _config()
    )
    assert _sent(messages) == []


def test_label_names_the_file(store: _FileStore, photo_12_mp: bytes) -> None:
    (message,) = prepare_model_messages(
        _turn([_attached(store, "photo", photo_12_mp)]), _config()
    )
    assert isinstance(message.content, list)
    assert TextContentPart(text="[attached image — file_id: photo]") in message.content
