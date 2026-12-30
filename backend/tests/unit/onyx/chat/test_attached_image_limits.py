"""Attached images that a provider would refuse still reach the model, in each
turn with the same bytes. `_provider` refuses what the providers document that
they refuse."""

import base64
import warnings
from collections import Counter
from collections.abc import Callable, Generator
from io import BytesIO
from typing import IO, Any
from unittest.mock import MagicMock

import pytest
from PIL import Image, ImageDraw

from onyx.chat import prompt_formatting, tool_images
from onyx.chat.models import (
    PromptMetadata,
    _read_incognito_message,
    serialize_incognito_message,
)
from onyx.chat.prompt_formatting import prepare_model_messages
from onyx.configs.constants import FileOrigin
from onyx.db.file_record import FileRecordNotFoundError
from onyx.file_processing.image_summarization import downscaled_jpeg
from onyx.file_store import model_images
from onyx.file_store.constants import COMPACT_MODEL_IMAGE_PREFIX, MODEL_IMAGE_PREFIX
from onyx.file_store.models import ChatFileType, ChatLoadedFile
from onyx.llm.factory import get_llm
from onyx.llm.interfaces import LLMConfig
from onyx.llm.models import (
    AssistantMessage,
    ImageContentPart,
    Message,
    TextContentPart,
    ToolCall,
    ToolResultMessage,
    UserMessage,
)
from onyx.tools.file_snapshot import SavedLoadedFile
from onyx.tools.models import CustomToolCallSummary, ToolResultFile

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
def panorama() -> bytes:
    """Over the limit of a side, and small in bytes."""
    return _encoded(_picture(8400, 1050), "JPEG", quality=90)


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


def test_the_model_learns_the_upright_size_of_a_reduced_photo(
    store: _FileStore, photo_50_mp: bytes
) -> None:
    messages = prepare_model_messages(
        _turn([_attached(store, "photo", photo_50_mp)]), _config()
    )
    assert "reduced from 6144x8160 to" in _texts(messages)


def test_a_large_photo_with_a_text_as_orientation_is_reduced(
    store: _FileStore,
) -> None:
    # One EXIF entry: the orientation tag with the type ASCII and the value "6".
    exif = b"Exif\0\0II*\0\x08\0\0\0\x01\0\x12\x01\x02\0\x02\0\0\x006\0\0\0\0\0\0\0"
    photo = _encoded(Image.new("RGB", (8400, 1050)), "JPEG", exif=exif)
    assert Image.open(BytesIO(photo)).getexif()[_EXIF_ORIENTATION_TAG] == "6"
    messages = prepare_model_messages(
        _turn([_attached(store, "photo", photo)]), _config()
    )
    (image,) = _provider(messages, "anthropic")
    assert image.width > image.height


def _waiting_agent_image() -> ChatLoadedFile:
    file = ChatLoadedFile.lazy_loaded(
        file_id="gone",
        file_type=ChatFileType.IMAGE,
        filename="gone.jpg",
        content_text=None,
        token_count=1,
        loader=lambda: b"",
    )
    return SavedLoadedFile.capture(file).restore()


def _incognito_image() -> ChatLoadedFile:
    saved = serialize_incognito_message(_turn([_waiting_agent_image()])[0])
    metadata = _read_incognito_message(saved).metadata
    assert isinstance(metadata, PromptMetadata) and metadata.image_files
    return metadata.image_files[0]


@pytest.mark.parametrize("restored", [_waiting_agent_image, _incognito_image])
def test_a_deleted_image_of_a_restored_chat_is_left_out(
    store: _FileStore,
    monkeypatch: pytest.MonkeyPatch,
    restored: Callable[[], ChatLoadedFile],
) -> None:
    """An agent that waits for an answer, and an incognito chat, restore their
    images from the file store. Its read raises when the file was deleted."""
    monkeypatch.setattr(
        "onyx.file_store.file_store.get_default_file_store", lambda: store
    )
    small = _encoded(_picture(80, 60), "PNG")
    history = _turn([restored()], [_attached(store, "kept", small)])
    for _ in range(2):
        messages = prepare_model_messages(history, _config())
        assert _sent(messages) == [small]


@pytest.mark.parametrize(
    "image_format, options, size, one_at_a_time",
    [
        ("JPEG", {}, (8400, 4200), False),
        ("JPEG", {"progressive": True}, (8400, 4200), True),
        ("WEBP", {}, (8400, 1050), True),
        ("PNG", {}, (8400, 1050), False),
        ("PNG", {}, (8400, 4200), True),
    ],
)
def test_an_image_that_takes_much_memory_is_reduced_alone(
    store: _FileStore,
    monkeypatch: pytest.MonkeyPatch,
    image_format: str,
    options: dict[str, Any],
    size: tuple[int, int],
    one_at_a_time: bool,
) -> None:
    lock = MagicMock()
    monkeypatch.setattr(model_images, "_LARGE_REDUCTION", lock)
    content = _encoded(Image.new("RGB", size, "red"), image_format, **options)
    messages = prepare_model_messages(
        _turn([_attached(store, "image", content)]), _config()
    )
    assert len(_provider(messages, "anthropic")) == 1
    assert lock.__enter__.called is one_at_a_time


def test_the_steps_of_a_turn_read_a_copy_once(
    store: _FileStore, panorama: bytes
) -> None:
    history = _turn([_attached(store, "photo", panorama)])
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
        pytest.param(
            _encoded(_picture(4032, 3024), "JPEG", quality=60), id="12 MP photo"
        ),
        pytest.param(
            _encoded(_picture(5712, 4284), "JPEG", quality=15), id="24 MP photo"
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
        picture = Image.linear_gradient("L").resize((8400, 1050))
        picture = picture.convert("I").point(lambda value: value * 257).convert(mode)
    else:
        picture = _picture(8400, 1050, mode)
    options: dict[str, Any] = (
        {"save_all": True, "append_images": [_picture(8400, 1050, "P")]}
        if image_format == "GIF"
        else {}
    )
    content = _encoded(picture, image_format, **options)
    messages = prepare_model_messages(
        _turn([_attached(store, "image", content)]), _config()
    )
    (image,) = _provider(messages, "anthropic")
    assert image.format == "JPEG"
    assert abs(image.width - 8 * image.height) <= 8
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


@pytest.mark.parametrize("text, background", [("white", 32), ("black", 255)])
def test_text_on_a_transparent_background_stays_visible(
    text: str, background: int
) -> None:
    picture = Image.new("RGBA", (800, 400), (0, 0, 0, 0))
    ImageDraw.Draw(picture).rectangle((100, 100, 300, 300), fill=text)
    with Image.open(BytesIO(downscaled_jpeg(_encoded(picture, "PNG"), 400))) as image:
        grey = image.convert("L")
        shown, empty = grey.getpixel((100, 100)), grey.getpixel((300, 100))
    assert isinstance(shown, int) and isinstance(empty, int)
    assert abs(empty - background) < 5
    assert abs(shown - empty) > 200


def test_a_transparent_16_bit_value_becomes_white() -> None:
    picture = Image.new("I;16", (600, 300), 32768)
    picture.paste(4096, (0, 0, 300, 300))
    content = _encoded(picture, "PNG", transparency=32768)
    with Image.open(BytesIO(downscaled_jpeg(content, 300))) as image:
        grey = image.convert("L")
        dark, clear = grey.getpixel((75, 75)), grey.getpixel((225, 75))
    assert isinstance(dark, int) and isinstance(clear, int)
    assert dark < 25 and clear > 250


def test_a_long_screenshot_stays_wide_enough_to_read(store: _FileStore) -> None:
    content = _encoded(_picture(1200, 12_000), "PNG")
    messages = prepare_model_messages(
        _turn([_attached(store, "long", content)]), _config("openai", "gpt-5.5")
    )
    (image,) = _provider(messages, "openai")
    assert image.width >= 700
    label = (
        "[attached image — file_id: long — reduced from 1200x12000 to "
        f"{image.width}x{image.height} pixels"
    )
    assert label in _texts(messages)
    assert "Do not guess text" in _texts(messages)

    # A later turn reads only the copy, and sends the same text.
    later = prepare_model_messages(
        _turn([_attached(store, "long", content)]), _config("openai", "gpt-5.5")
    )
    assert later == messages
    assert store.reads["long"] == 1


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


_AZURE_KEY: dict[str, Any] = {
    "api_base": "https://res.services.ai.azure.com",
    "api_key": "key",
}
_GATEWAY: dict[str, Any] = {"api_base": "https://gateway.example.com", "api_key": "key"}


@pytest.mark.parametrize(
    "provider, model, options, request_mb",
    [
        ("anthropic", "claude-opus-5-5", {"api_key": "key"}, 128),
        (
            "anthropic",
            "claude-opus-5-5",
            {"api_key": "key", "api_base": "https://api.anthropic.com"},
            128,
        ),
        ("anthropic", "claude-opus-5-5", _GATEWAY, 20),
        ("azure", "claude-opus-5-5", _AZURE_KEY, 32),
        ("azure", "alias", {**_AZURE_KEY, "base_model": "claude-opus-5-5"}, 32),
        (
            "azure",
            "claude-opus-5-5",
            {"api_base": "https://res.openai.azure.com", "api_key": "key"},
            32,
        ),
        ("azure", "claude-opus-5-5", _GATEWAY, 20),
        ("azure_ai", "claude-opus-5-5", _AZURE_KEY, 32),
        ("azure", "gpt-5.5", _AZURE_KEY, 128),
        ("vertex_ai", "claude-opus-5-5", {}, 30),
        ("vertex_ai", "gemini-3.1-pro", {}, 128),
        ("bedrock", "us.anthropic.claude-opus-5-5", {}, 20),
        ("bedrock_converse", "us.anthropic.claude-opus-5-5", {}, 20),
        ("bedrock", "us.amazon.nova-pro-v1:0", {}, 20),
        ("litellm_proxy", "claude-opus-5-5", _GATEWAY, 20),
        ("openai_compatible", "claude-opus-5-5", _GATEWAY, 20),
        ("openrouter", "anthropic/claude-opus-5.5", {"api_key": "key"}, 20),
        ("portkey", "@team/claude-opus-5-5", _GATEWAY, 20),
        ("bifrost", "anthropic/claude-opus-5-5", _GATEWAY, 20),
        ("litellm_proxy", "gpt-5.5", _GATEWAY, 128),
        ("openai", "gpt-5.5", {"api_key": "key"}, 128),
    ],
)
def test_each_deployment_gets_the_request_limit_of_its_platform(
    provider: str, model: str, options: dict[str, Any], request_mb: int
) -> None:
    """With the configuration that the factory makes, as the chat uses it."""
    config = get_llm(
        provider=provider,
        model=model,
        max_input_tokens=200_000,
        deployment_name=None,
        supports_images=True,
        **options,
    ).config
    assert prompt_formatting._max_image_bytes(config) == request_mb * _MB * 9 // 10


def test_claude_on_azure_gets_photos_within_the_limit_of_foundry(
    store: _FileStore,
) -> None:
    content = _encoded(Image.effect_noise((1800, 1500), 90), "PNG")
    config = get_llm(
        provider="azure",
        model="claude-opus-5-5",
        max_input_tokens=200_000,
        deployment_name=None,
        supports_images=True,
        **_AZURE_KEY,
    ).config
    turns = _turn(*([_attached(store, f"p{n}", content)] for n in range(12)))
    assert len(_provider(prepare_model_messages(turns, config), "azure")) == 12


def _tool_step(store: _FileStore, file_id: str, content: bytes) -> list[Message]:
    store.files[file_id] = content
    call = ToolCall(id=f"call-{file_id}", name="shot", arguments={})
    return [
        AssistantMessage(content=[call]),
        ToolResultMessage(
            tool_call_id=call.id,
            tool_name=call.name,
            content="Done.",
            details=CustomToolCallSummary(
                tool_name="shot",
                response_type="mcp",
                tool_result=None,
                files=[
                    ToolResultFile(
                        file_id=file_id, name=f"{file_id}.png", mime_type="image/png"
                    )
                ],
            ),
        ),
    ]


@pytest.fixture
def tool_store(
    store: _FileStore, monkeypatch: pytest.MonkeyPatch
) -> Generator[_FileStore, None, None]:
    class Record:
        file_size = None

    tool_file_store = MagicMock()
    tool_file_store.read_file_record.return_value = Record()
    tool_file_store.read_file.side_effect = store.read_file
    monkeypatch.setattr(tool_images, "get_default_file_store", lambda: tool_file_store)
    tool_images._prepared_image.cache_clear()
    yield store
    tool_images._prepared_image.cache_clear()


def _all_image_urls(messages: list[Message]) -> list[list[str]]:
    """The images of each message, also those inside a tool result."""
    return [
        [
            part.image_url.url
            for part in (
                message.model_parts or []
                if isinstance(message, ToolResultMessage)
                else message.content
            )
            if isinstance(part, ImageContentPart)
        ]
        for message in messages
        if isinstance(message, (UserMessage, ToolResultMessage))
    ]


def test_photos_and_tool_images_fit_the_request_together(
    tool_store: _FileStore,
) -> None:
    photo = _encoded(Image.effect_noise((1800, 1500), 90), "PNG")
    shot = _encoded(Image.effect_noise((1500, 1500), 90), "PNG")
    config = _config("bedrock")
    photos = 4
    history = _turn(*([_attached(tool_store, f"p{n}", photo)] for n in range(photos)))
    alone = _all_image_urls(prepare_model_messages(history, config))
    assert 12 * _MB < sum(len(url) for urls in alone for url in urls) < 18 * _MB

    first_photo_urls = set()
    tool_counts = []
    for n in range(14):
        history.extend(_tool_step(tool_store, f"shot{n}", shot))
        urls = _all_image_urls(prepare_model_messages(history, config))
        assert sum(len(url) for message in urls for url in message) <= 18 * _MB
        assert all(len(message) == 1 for message in urls[:photos])
        first_photo_urls.add(tuple(message[0] for message in urls[:photos]))
        tool_counts.append(sum(map(len, urls[photos:])))
        assert urls[-1], "the newest tool image is there"
    # Later tool images do not change the photos of the earlier turns.
    assert len(first_photo_urls) == 1
    assert max(tool_counts) >= 2


def test_tool_images_alone_keep_their_cap(tool_store: _FileStore) -> None:
    shot = _encoded(_picture(700, 500), "PNG")
    history = _turn([])
    counts = []
    for n in range(12):
        history.extend(_tool_step(tool_store, f"shot{n}", shot))
        urls = _all_image_urls(prepare_model_messages(history, _config("bedrock")))
        counts.append(sum(map(len, urls)))
    assert counts == [*range(1, 11), 6, 7]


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
        ((8400, 1000), 0.5, "damaged"),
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


def test_a_deleted_photo_leaves_no_copy(store: _FileStore, panorama: bytes) -> None:
    photo = _attached(store, "photo", panorama)
    # Its bytes are read before the delete, the copy is stored after it.
    assert photo.model_copy().content
    del store.files["photo"]
    prepare_model_messages(_turn([photo]), _config())
    assert store.files == {}

    messages = prepare_model_messages(_turn([_attached(store, "gone", b"")]), _config())
    del store.files["gone"]
    assert _sent(messages) == []


def test_a_store_that_fails_does_not_stop_the_question(
    store: _FileStore, panorama: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_: object, **__: object) -> None:
        raise ConnectionError("storage is down")

    photo = _attached(store, "photo", panorama)
    assert photo.model_copy().content
    monkeypatch.setattr(store, "save_file", fail)
    monkeypatch.setattr(store, "read_file", fail)
    messages = prepare_model_messages(_turn([photo]), _config())
    assert len(_provider(messages, "anthropic")) == 1


def test_a_new_upload_is_reduced_before_its_first_question(
    store: _FileStore, panorama: bytes
) -> None:
    store.files.update(photo=panorama, small=_encoded(_picture(80, 60), "PNG"))
    model_images.store_model_image("photo")
    model_images.store_model_image("small")
    assert set(store.files) == {"photo", "small", f"{MODEL_IMAGE_PREFIX}photo"}
    store.reads.clear()
    prepare_model_messages(_turn([_attached(store, "photo", panorama)]), _config())
    assert store.reads["photo"] == 0
    assert f"{COMPACT_MODEL_IMAGE_PREFIX}photo" not in store.files


def test_a_format_that_no_provider_takes_is_left_out(store: _FileStore) -> None:
    """HEIC, as before: the upload refuses it, but an API client can name one."""
    heic = b"\x00\x00\x00\x18ftypheic" + bytes(5 * _MB)
    messages = prepare_model_messages(
        _turn([_attached(store, "photo", heic)]), _config()
    )
    assert _sent(messages) == []


def test_label_of_an_unchanged_image_stays_the_same(store: _FileStore) -> None:
    small = _encoded(_picture(80, 60), "PNG")
    (message,) = prepare_model_messages(
        _turn([_attached(store, "photo", small)]), _config()
    )
    assert isinstance(message.content, list)
    assert TextContentPart(text="[attached image — file_id: photo]") in message.content
