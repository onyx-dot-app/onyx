import io
from uuid import UUID

from sqlalchemy.orm import Session
from typing_extensions import override

from onyx.agents.tools import ToolInvocation
from onyx.configs.app_configs import DISABLE_VECTOR_DB
from onyx.db.access import is_chat_output_file_of_session
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.user_file import get_user_file_metadata
from onyx.file_processing.extract_file_text import extract_file_text
from onyx.file_store.models import ChatFileType, InMemoryChatFile, UserFileMetadata
from onyx.file_store.utils import load_chat_file_by_id, load_user_file_content
from onyx.llm.models import ToolDefinition, ToolResult
from onyx.tools.constants import (
    CHAT_FILES_NAMESPACE,
    CHAT_FILES_NAMESPACE_DESCRIPTION,
    FILE_READER_MAX_CHARS,
)
from onyx.tools.interface import (
    Tool,
    parse_tool_arguments,
    tool_definition_from_arguments,
)
from onyx.tools.models import (
    CodeModeExposure,
    CodeModeFunctionName,
    CodeModeResultKind,
    CodeModeResultSpec,
    FileReaderArguments,
    FileReadResult,
    ToolCallException,
    ToolContext,
)
from onyx.tools.ordering import ToolRank
from onyx.utils.logger import setup_logger

logger = setup_logger()

PREVIEW_CHARS = 500


class FileReaderTool(Tool):
    rank = ToolRank.READ_FILE
    # A chat can get files, and so this tool, after it starts.
    code_mode_exposure = CodeModeExposure.DEFERRED
    NAME = "read_file"
    DISPLAY_NAME = "File Reader"
    DESCRIPTION = (
        "Read a section of a user-uploaded file, or of a text file that a "
        "tool returned, by character offset. "
        "Returns up to 16000 characters starting from the given offset."
    )

    def __init__(
        self,
        tool_id: int,
        user_file_ids: list[UUID],
        chat_file_ids: list[UUID],
        chat_session_id: UUID | None = None,
    ) -> None:
        self._id = tool_id
        self._user_file_ids = set(user_file_ids)
        self._chat_file_ids = set(chat_file_ids)
        # Tool output files stamped with this session are readable too, also
        # the ones that a tool returned after the turn started.
        self._chat_session_id = chat_session_id

    @property
    def id(self) -> int:
        return self._id

    @property
    def code_mode_function_name(self) -> CodeModeFunctionName:
        return CodeModeFunctionName(
            name=self.NAME,
            namespace=CHAT_FILES_NAMESPACE,
            namespace_description=CHAT_FILES_NAMESPACE_DESCRIPTION,
            qualified_name=self.NAME,
        )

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
        return CodeModeResultSpec(kind=CodeModeResultKind.TEXT, annotation="str")

    @override
    @classmethod
    def is_available(cls, db_session: Session) -> bool:  # noqa: ARG003
        # TODO(evan): temporary – gate behind DISABLE_VECTOR_DB until the tool is
        # generalised for standard (vector-DB-enabled) deployments.
        return DISABLE_VECTOR_DB

    def tool_definition(self) -> ToolDefinition:
        return tool_definition_from_arguments(
            self.name, self.description, FileReaderArguments, strict=True
        )

    def _validate_file_id(self, raw_file_id: str) -> UUID:
        try:
            file_id = UUID(raw_file_id)
        except ValueError:
            raise ToolCallException(
                message=f"Invalid file_id: {raw_file_id}",
                llm_facing_message=f"'{raw_file_id}' is not a valid file UUID.",
            )

        if (
            file_id not in self._user_file_ids
            and file_id not in self._chat_file_ids
            and not self._is_tool_output_file(file_id)
        ):
            raise ToolCallException(
                message=f"File {file_id} not in available files",
                llm_facing_message=(
                    f"File '{file_id}' is not available. Please use one of the file IDs listed in the context."
                ),
            )

        return file_id

    def _is_tool_output_file(self, file_id: UUID) -> bool:
        if self._chat_session_id is None:
            return False
        with get_session_with_current_tenant() as db_session:
            return is_chat_output_file_of_session(
                db_session, str(file_id), self._chat_session_id
            )

    def _load_file(self, file_id: UUID) -> InMemoryChatFile:
        if file_id in self._user_file_ids:
            with get_session_with_current_tenant() as db_session:
                metadata: UserFileMetadata = get_user_file_metadata(file_id, db_session)
            return load_user_file_content(metadata)
        return load_chat_file_by_id(str(file_id))

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        arguments = parse_tool_arguments(FileReaderArguments, invocation.arguments)
        raw_file_id = arguments.file_id
        file_id = self._validate_file_id(raw_file_id)
        start_char = max(0, arguments.start_char)
        num_chars = min(
            FILE_READER_MAX_CHARS,
            max(1, arguments.num_chars),
        )

        chat_file = self._load_file(file_id)

        # Only PLAIN_TEXT and TABULAR are guaranteed to contain actual text bytes.
        # DOC type in a loaded file means plaintext extraction failed and the
        # content is the original binary (e.g. raw PDF/DOCX bytes).
        if chat_file.file_type not in (
            ChatFileType.PLAIN_TEXT,
            ChatFileType.TABULAR,
        ):
            raise ToolCallException(
                message=f"File {file_id} is not a text file (type={chat_file.file_type})",
                llm_facing_message=(
                    f"File '{chat_file.filename or file_id}' is a {chat_file.file_type.value} file and cannot be read as text."
                ),
            )

        try:
            if chat_file.file_type == ChatFileType.PLAIN_TEXT:
                full_text = chat_file.content.decode("utf-8", errors="replace")
            else:
                full_text = (
                    extract_file_text(
                        file=io.BytesIO(chat_file.content),
                        file_name=chat_file.filename or "",
                        break_on_unprocessable=False,
                    )
                    or ""
                )
        except ToolCallException:
            raise
        except Exception:
            raise ToolCallException(
                message=f"Failed to decode file {file_id}",
                llm_facing_message="The file could not be read as text.",
            )

        total_chars = len(full_text)
        end_char = min(start_char + num_chars, total_chars)
        section = full_text[start_char:end_char]

        file_name = chat_file.filename or str(file_id)

        preview_start = section[:PREVIEW_CHARS]
        preview_end = section[-PREVIEW_CHARS:] if len(section) > PREVIEW_CHARS else ""

        summary = FileReadResult(
            file_name=file_name,
            file_id=str(file_id),
            start_char=start_char,
            end_char=end_char,
            total_chars=total_chars,
            preview_start=preview_start,
            preview_end=preview_end,
        )

        has_more = end_char < total_chars
        header = (
            f"File: {file_name}\nCharacters {start_char}-{end_char} of {total_chars}"
        )
        if has_more:
            header += f" (use start_char={end_char} to continue reading)"

        llm_response = f"{header}\n\n{section}"

        return ToolResult(
            details=summary,
            content=llm_response,
        )
