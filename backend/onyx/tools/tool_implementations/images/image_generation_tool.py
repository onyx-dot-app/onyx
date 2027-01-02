import contextvars
import json
from concurrent.futures import Future, ThreadPoolExecutor, wait
from typing import cast
from uuid import UUID

import requests
from sqlalchemy.orm import Session
from typing_extensions import override

from onyx.access.access import user_can_access_chat_file
from onyx.agents.tools import ToolInvocation
from onyx.configs.app_configs import IMAGE_MODEL_NAME, IMAGE_MODEL_PROVIDER
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import UsageType
from onyx.db.models import User
from onyx.error_handling.exceptions import OnyxError
from onyx.file_store.models import ChatFileType
from onyx.file_store.utils import (
    build_frontend_file_url,
    load_chat_file_by_id,
    save_files,
)
from onyx.image_gen.factory import get_image_generation_provider
from onyx.image_gen.generation import (
    generate_images_with_provider,
    is_image_generation_configured,
)
from onyx.image_gen.interfaces import (
    ImageGenerationProviderCredentials,
    ImageShape,
    ReferenceImage,
)
from onyx.llm.cancellation import AgentCancelled
from onyx.llm.models import ToolDefinition, ToolResult
from onyx.prompts.tool_prompts import GENERATE_IMAGE_DESCRIPTION
from onyx.server.usage_limits import check_usage_and_raise, is_usage_type_limited
from onyx.tools.interface import (
    Tool,
    parse_tool_arguments,
    tool_definition_from_arguments,
)
from onyx.tools.models import (
    CodeModeExposure,
    CodeModeResultKind,
    CodeModeResultSpec,
    GeneratedImage,
    ToolCallException,
    ToolContext,
    ToolExecutionException,
)
from onyx.tools.ordering import ToolRank
from onyx.tools.tool_implementations.images.models import (
    FinalImageGenerationResponse,
    ImageGenerationArguments,
    ImageGenerationResponse,
    ImageResult,
)
from onyx.utils.b64 import get_image_type_from_bytes
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()

CANCELLATION_POLL_INTERVAL = 5.0


class ImageGenerationTool(Tool):
    rank = ToolRank.IMAGE_GENERATION
    NAME = "generate_image"
    DESCRIPTION = GENERATE_IMAGE_DESCRIPTION
    DISPLAY_NAME = "Image Generation"

    def __init__(
        self,
        image_generation_credentials: ImageGenerationProviderCredentials,
        tool_id: int,
        chat_session_id: UUID,
        model: str = IMAGE_MODEL_NAME,
        provider: str = IMAGE_MODEL_PROVIDER,
        num_imgs: int = 1,
        user: User | None = None,
    ) -> None:
        self.model = model
        self._chat_session_id = chat_session_id
        # The user whose images count toward the playground's per-user limit,
        # and who must be able to read each reference image.
        self._user = user
        self._user_id = user.id if user is not None else None
        self.provider = provider
        self.num_imgs = num_imgs

        self._credentials = image_generation_credentials
        self.img_provider = get_image_generation_provider(
            provider, image_generation_credentials
        )

        self._id = tool_id

    @property
    def id(self) -> int:
        return self._id

    code_mode_exposure = CodeModeExposure.IMMEDIATE

    @property
    def name(self) -> str:
        return self.NAME

    @property
    def description(self) -> str:
        return self.DESCRIPTION

    @property
    def display_name(self) -> str:
        return self.DISPLAY_NAME

    @property
    def code_mode_result(self) -> CodeModeResultSpec:
        return CodeModeResultSpec(
            kind=CodeModeResultKind.AUTO,
            annotation=f"list[{ImageResult.__name__}]",
            model=ImageResult,
            returns="The images are shown to the user automatically.",
        )

    @override
    @classmethod
    def is_available(cls, db_session: Session) -> bool:
        """Available if a default image generation config exists with valid credentials."""
        return is_image_generation_configured(db_session)

    def tool_definition(self) -> ToolDefinition:
        return tool_definition_from_arguments(
            self.name, self.description, ImageGenerationArguments, strict=True
        )

    def _generate_image(
        self,
        prompt: str,
        shape: ImageShape,
        reference_images: list[ReferenceImage] | None = None,
    ) -> ImageGenerationResponse:
        try:
            generated = generate_images_with_provider(
                provider=self.img_provider,
                model=self.model,
                credentials=self._credentials,
                prompt=prompt,
                shape=shape,
                n=1,
                reference_images=reference_images,
            )
            first = generated[0]
            return ImageGenerationResponse(
                revised_prompt=first.revised_prompt,
                image_data=first.b64_data,
            )

        except requests.RequestException as e:
            logger.error("Error fetching or converting image: %s", e)
            raise ToolExecutionException(
                "Failed to fetch or convert the generated image", emit_error_packet=True
            )
        except Exception as e:
            logger.debug("Error occurred during image generation: %s", e)

            error_message = str(e)
            if "OpenAIException" in str(type(e)):
                if (
                    "Your request was rejected as a result of our safety system"
                    in error_message
                ):
                    raise ToolExecutionException(
                        (
                            "The image generation request was rejected due to OpenAI's content policy. "
                            "Please try a different prompt."
                        ),
                        emit_error_packet=True,
                    )
                elif "Invalid image URL" in error_message:
                    raise ToolExecutionException(
                        "Invalid image URL provided for image generation.",
                        emit_error_packet=True,
                    )
                elif "invalid_request_error" in error_message:
                    raise ToolExecutionException(
                        "Invalid request for image generation. Please check your input.",
                        emit_error_packet=True,
                    )

            raise ToolExecutionException(
                f"An error occurred during image generation. error={error_message}",
                emit_error_packet=True,
            )

    def _resolve_reference_image_file_ids(
        self,
        reference_image_file_ids: list[str],
    ) -> list[str]:
        if not reference_image_file_ids:
            return []

        if not self.img_provider.supports_reference_images:
            raise ToolCallException(
                message=(
                    f"Reference images requested but provider '{self.provider}' does not support image-editing context."
                ),
                llm_facing_message=(
                    "This image provider does not support editing from existing images. "
                    "Try text-only generation, or switch to a provider/model that supports image edits."
                ),
            )

        max_reference_images = self.img_provider.max_reference_images
        if max_reference_images > 0:
            return reference_image_file_ids[:max_reference_images]
        return reference_image_file_ids

    def _check_reference_image_access(self, file_ids: list[str]) -> None:
        """The model passes the IDs, and a user can make it pass any ID. So
        a reference image is read only when the user can read the file
        through GET /chat/file. The refusal reads like a missing file, so
        that a caller cannot probe for files."""
        if not file_ids:
            return
        if self._user is None:
            denied = file_ids
        else:
            with get_session_with_current_tenant() as db_session:
                denied = [
                    file_id
                    for file_id in file_ids
                    if not user_can_access_chat_file(file_id, self._user, db_session)
                ]
        if denied:
            raise ToolCallException(
                message=f"The user cannot read reference image file '{denied[0]}'",
                llm_facing_message=(
                    f"Reference image file '{denied[0]}' could not be loaded. "
                    "Use file_id values returned by previous generate_image calls."
                ),
            )

    def _load_reference_images(
        self,
        reference_image_file_ids: list[str],
    ) -> list[ReferenceImage]:
        self._check_reference_image_access(reference_image_file_ids)
        reference_images: list[ReferenceImage] = []

        for file_id in reference_image_file_ids:
            try:
                loaded_file = load_chat_file_by_id(file_id)
            except Exception as e:
                raise ToolCallException(
                    message=f"Could not load reference image file '{file_id}': {e}",
                    llm_facing_message=(
                        f"Reference image file '{file_id}' could not be loaded. "
                        "Use file_id values returned by previous generate_image calls."
                    ),
                )

            if loaded_file.file_type != ChatFileType.IMAGE:
                raise ToolCallException(
                    message=f"Reference file '{file_id}' is not an image",
                    llm_facing_message=f"Reference file '{file_id}' is not an image.",
                )

            try:
                mime_type = get_image_type_from_bytes(loaded_file.content)
            except Exception as e:
                raise ToolCallException(
                    message=f"Unsupported reference image format for '{file_id}': {e}",
                    llm_facing_message=(
                        f"Reference image '{file_id}' has an unsupported format. Only PNG, JPEG, GIF, and WEBP are supported."
                    ),
                )

            reference_images.append(
                ReferenceImage(
                    data=loaded_file.content,
                    mime_type=mime_type,
                )
            )

        return reference_images

    def _check_image_limit(self) -> None:
        """On the playground, refuse once the user has used their trial images.
        The refusal goes back to the model as the tool's answer, so it tells
        the user instead of the turn failing.

        The limit is soft on purpose. Nothing is reserved: image calls in one
        model step run in parallel, and a user can run two turns at once, so
        calls that start together all pass at four images and a user can end
        a few images over the limit. That is accepted: a trial user should see
        the tool make several images at once, and a few extra images cost
        cents. Do not make the calls sequential or add a reservation to make
        the count exact."""
        if self._user_id is None or not is_usage_type_limited(
            UsageType.IMAGE_GENERATIONS
        ):
            return
        with get_session_with_current_tenant() as db_session:
            try:
                check_usage_and_raise(
                    db_session=db_session,
                    usage_type=UsageType.IMAGE_GENERATIONS,
                    tenant_id=get_current_tenant_id(),
                    pending_amount=self.num_imgs,
                    user_id=self._user_id,
                )
            except OnyxError as error:
                raise ToolCallException(
                    message=f"Image limit reached: {error.detail}",
                    llm_facing_message=error.detail,
                ) from error

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        self._check_image_limit()
        arguments = parse_tool_arguments(ImageGenerationArguments, invocation.arguments)
        prompt = arguments.prompt
        shape = arguments.shape
        reference_image_file_ids = self._resolve_reference_image_file_ids(
            arguments.reference_image_file_ids
        )
        reference_images = self._load_reference_images(reference_image_file_ids)

        executor = ThreadPoolExecutor(max_workers=self.num_imgs)
        futures: list[Future[ImageGenerationResponse]] = []
        try:
            futures.extend(
                cast(
                    Future[ImageGenerationResponse],
                    executor.submit(
                        contextvars.copy_context().run,
                        self._generate_image,
                        prompt,
                        shape,
                        reference_images or None,
                    ),
                )
                for _ in range(self.num_imgs)
            )
            pending = set(futures)
            while pending:
                invocation.cancellation.check()
                _, pending = wait(pending, timeout=CANCELLATION_POLL_INTERVAL)
            image_generation_responses = [future.result() for future in futures]
        finally:
            # The runtime retains this tool worker until its provider jobs finish.
            executor.shutdown(wait=True, cancel_futures=True)
            if invocation.cancellation.cancelled:
                for future in futures:
                    if future.cancelled():
                        continue
                    error = future.exception()
                    if error is not None and not isinstance(error, AgentCancelled):
                        logger.error(
                            "Image provider failed after cancellation",
                            exc_info=(type(error), error, error.__traceback__),
                        )

        invocation.cancellation.check()
        file_ids = save_files(
            base64_files=[img.image_data for img in image_generation_responses],
            chat_session_id=self._chat_session_id,
        )
        generated_images_metadata = [
            GeneratedImage(
                file_id=file_id,
                url=build_frontend_file_url(file_id),
                revised_prompt=img.revised_prompt,
                shape=shape.value,
            )
            for img, file_id in zip(image_generation_responses, file_ids, strict=True)
        ]

        final_image_generation_response = FinalImageGenerationResponse(
            generated_images=generated_images_metadata
        )

        content = json.dumps(
            [
                ImageResult(
                    file_id=img.file_id, revised_prompt=img.revised_prompt
                ).model_dump()
                for img in generated_images_metadata
            ]
        )

        return ToolResult(
            details=final_image_generation_response,
            content=content,
        )
