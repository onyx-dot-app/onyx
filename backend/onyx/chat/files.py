import io
from collections.abc import Sequence
from typing import cast
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy.orm import Session

from onyx.chat.models import (
    AvailableFiles,
    ContextUserFiles,
    FileContextResult,
    PlacedChatFiles,
    PromptMetadata,
    SearchParams,
)
from onyx.configs.app_configs import DISABLE_VECTOR_DB
from onyx.configs.chat_configs import (
    SESSION_FILE_LIST_MAX_CHARS,
    SESSION_FILE_LIST_MAX_FILES,
)
from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.db.chat import (
    get_chat_published_files,
    get_chat_session_file_descriptors,
    get_newest_published_files,
    get_version_stored_file_ids,
)
from onyx.db.enums import UserFileStatus
from onyx.db.file_record import FileRecordNotFoundError
from onyx.db.library_chat_files import list_chat_files, seen_versions
from onyx.db.library_checkouts import Checkout, list_checkouts_for_chat
from onyx.db.models import ChatMessage, ChatSession, Persona, UserFile
from onyx.db.persona import user_can_access_persona
from onyx.db.projects import get_user_files_from_project
from onyx.file_processing.extract_file_text import extract_file_text
from onyx.file_store.models import (
    ChatFileInput,
    ChatFileType,
    ChatLoadedFile,
    ContextFileMetadata,
    ExtractedContextFiles,
    FileDescriptor,
    FileToolMetadata,
    InMemoryChatFile,
    SessionFile,
    SessionFileSource,
    UserFileMetadata,
)
from onyx.file_store.utils import (
    get_default_file_store,
    get_or_extract_plaintext,
    load_in_memory_chat_files,
    plaintext_file_name_for_id,
)
from onyx.llm.constants import APPROX_CHARS_PER_TOKEN
from onyx.llm.models import UserMessage
from onyx.prompts.chat_prompts import (
    CONTENT_PENDING_NOTICE,
    CONTENT_UNAVAILABLE_NOTICE,
    LIBRARY_FILE_COPY,
    LIBRARY_FILE_COPY_VERSION,
    LIBRARY_FILE_LINE,
    LIBRARY_FILE_NOT_READ,
    LIBRARY_FILES_COPY_FIELD,
    LIBRARY_FILES_COPY_RULE,
    LIBRARY_FILES_MORE_LINE,
    LIBRARY_FILES_PROMPT,
    LIBRARY_PATH_NEWER,
    SESSION_FILES_OVER_LIMIT_PROMPT,
    SESSION_FILES_PROMPT,
    SESSION_ID_PROMPT,
)
from onyx.server.features.sandbox.harness_base import (
    AGENT_FILES_DIR,
    CHAT_FILES_DIR,
    PROJECT_FILES_DIR,
    TOOL_FILES_DIR,
    chat_file_name,
)
from onyx.server.query_and_chat.chat_utils import (
    mime_type_to_chat_file_type,
)
from onyx.tools.models import ChatFile, SearchToolUsage
from onyx.tools.tool_implementations.sandbox.models import (
    PublishedFileView,
    VmChatFile,
)
from onyx.utils.logger import setup_logger
from onyx.utils.threadpool_concurrency import run_functions_tuples_in_parallel

logger = setup_logger()


def collect_available_file_ids(
    chat_history: list[ChatMessage],
    context_user_files: list[UserFileMetadata],
) -> AvailableFiles:
    """Collect all file IDs the FileReaderTool should be allowed to access.

    Returns *separate* lists for chat-attached files (``file_record`` IDs) and
    project/user files (``user_file`` IDs) so the tool can pick the right
    loader without a try/except fallback."""
    chat_file_ids: set[UUID] = set()
    user_file_ids: set[UUID] = set()
    chat_has_tool_files = False

    for msg in chat_history:
        if not msg.files:
            continue
        for fd in msg.files:
            chat_has_tool_files = chat_has_tool_files or bool(fd.get("tool_output"))
            try:
                chat_file_ids.add(UUID(fd["id"]))
            except (ValueError, KeyError):
                pass
            # The session file list gives an attachment's user file ID.
            user_file_id = fd.get("user_file_id")
            if user_file_id:
                try:
                    user_file_ids.add(UUID(user_file_id))
                except ValueError:
                    pass

    user_file_ids.update(file.id for file in context_user_files)

    return AvailableFiles(
        user_file_ids=list(user_file_ids),
        chat_file_ids=list(chat_file_ids),
        chat_has_tool_files=chat_has_tool_files,
    )


def _canonical_id(file_id: str) -> str:
    """A UUID in its canonical form, so that one file has one key."""
    try:
        return str(UUID(file_id))
    except ValueError:
        return file_id


def list_session_files(
    chat_history: Sequence[ChatMessage],
    context_files: ContextUserFiles,
    live_descriptors: Sequence[FileDescriptor] = (),
) -> list[SessionFile]:
    """The files that a chat's agent can use, each once: the attachments of
    the chat's messages, then the project's files, then the agent's.
    `live_descriptors`: the current request's attachments, whose names a
    content-free turn does not store."""
    context_user_files = [*context_files.project, *context_files.agent]
    # An attachment can name a project or agent file by its stored file ID.
    user_file_ids_by_stored_id = {
        user_file.file_id: str(user_file.id) for user_file in context_user_files
    }
    context_names = {
        str(user_file.id): user_file.name for user_file in context_user_files
    }
    live_names = {
        descriptor["id"]: descriptor["name"]
        for descriptor in live_descriptors
        if descriptor.get("name")
    }
    files: dict[str, SessionFile] = {}
    for message in chat_history:
        for descriptor in message.files or []:
            file_id = _canonical_id(
                descriptor.get("user_file_id")
                or user_file_ids_by_stored_id.get(descriptor["id"])
                or descriptor["id"]
            )
            files.setdefault(
                file_id,
                SessionFile(
                    file_id=file_id,
                    # A content-free turn keeps no file names.
                    filename=descriptor.get("name")
                    or live_names.get(descriptor["id"])
                    or context_names.get(file_id)
                    or file_id,
                    source=SessionFileSource.TOOL
                    if descriptor.get("tool_output")
                    else SessionFileSource.CHAT,
                ),
            )
    for source, user_files in (
        (SessionFileSource.PROJECT, context_files.project),
        (SessionFileSource.AGENT, context_files.agent),
    ):
        for user_file in user_files:
            file_id = str(user_file.id)
            files.setdefault(
                file_id,
                SessionFile(file_id=file_id, filename=user_file.name, source=source),
            )
    return list(files.values())


def chat_session_stored_file_ids(
    chat_session: ChatSession, db_session: Session, *, attachments_only: bool
) -> set[str]:
    """The stored file IDs of the files of a chat that its agent can use, on
    every branch: the same sources as `list_session_files`. The agent's files
    count only while the chat's owner can use the agent, as for a new turn,
    whoever asks. `attachments_only` leaves out the project's and the
    agent's files."""
    attachment_ids = {
        descriptor["id"]
        for descriptor in get_chat_session_file_descriptors(chat_session.id, db_session)
    }
    owner = chat_session.user
    if attachments_only or owner is None:
        return attachment_ids
    # Read the project's files on their own: `resolve_context_user_files`
    # leaves out a project file that is also an agent file.
    project_ids = (
        {
            user_file.file_id
            for user_file in get_user_files_from_project(
                project_id=chat_session.project_id,
                user_id=owner.id,
                db_session=db_session,
            )
        }
        if chat_session.project_id
        else set()
    )
    persona = chat_session.persona
    agent_ids = (
        {user_file.file_id for user_file in persona.user_files}
        if persona is not None
        and persona.id != DEFAULT_PERSONA_ID
        and user_can_access_persona(db_session, persona.id, owner)
        else set()
    )
    return attachment_ids | project_ids | agent_ids


def build_session_files_prompt(
    chat_session_id: UUID, files: Sequence[SessionFile]
) -> str | None:
    """The prompt section that gives the chat session ID and lists the chat's
    files, or gives only their count when there are too many to list."""
    if not files:
        return None
    file_lines = _session_file_lines(files)
    if file_lines is None:
        return SESSION_FILES_OVER_LIMIT_PROMPT.format(
            chat_session_id=chat_session_id, file_count=len(files)
        )
    return SESSION_FILES_PROMPT.format(
        chat_session_id=chat_session_id, file_lines=file_lines
    )


class _LibraryFilesSection(BaseModel):
    prompt: str
    # The stored file IDs of each version of the listed files.
    stored_file_ids: frozenset[str]


def build_chat_files_prompt(
    db_session: Session,
    chat_session_id: UUID,
    session_files: Sequence[SessionFile],
    *,
    library: bool,
    vm: bool,
) -> str | None:
    """The chat's files section, then, with `library`, its Library files
    section. A session file that is a version of a listed Library file is
    left out of the first, so the model sees each file once."""
    section = (
        _library_files_section(db_session, chat_session_id, vm=vm) if library else None
    )
    files = (
        session_files
        if section is None
        else [f for f in session_files if f.file_id not in section.stored_file_ids]
    )
    session_prompt = build_session_files_prompt(chat_session_id, files)
    if session_prompt is None and len(files) != len(session_files):
        # The tools still need the chat session ID.
        session_prompt = SESSION_ID_PROMPT.format(chat_session_id=chat_session_id)
    return (
        "\n\n".join(
            filter(None, (session_prompt, None if section is None else section.prompt))
        )
        or None
    )


# The VM copies that the line of one Library file names.
MAX_LISTED_COPIES = 5


def _library_files_section(
    db_session: Session, chat_session_id: UUID, *, vm: bool
) -> _LibraryFilesSection | None:
    """The chat's Library files, at most SESSION_FILE_LIST_MAX_FILES of
    them: the chat's checkouts, the latest change first, then the files that
    the chat read, wrote, attached or opened, then the files that it
    published with neither, such as the documents of library_write. Without
    `vm` (a turn with only the document tools), no line names a VM copy."""
    published = [
        file
        for file in get_chat_published_files(chat_session_id, db_session)
        if file.version is not None
    ]
    checkouts = list_checkouts_for_chat(db_session, chat_session_id=chat_session_id)
    working = list_chat_files(db_session, chat_session_id)
    copies: dict[UUID, list[Checkout]] = {}
    for checkout in checkouts:
        copies.setdefault(checkout.file_id, []).append(checkout)
    newest = get_newest_published_files(
        db_session,
        set(copies)
        | {file.file_id for file in working}
        | {file.artifact_id for file in published if file.artifact_id is not None},
    )
    # `working` is cut to the files of the list.
    seen = seen_versions(db_session, chat_session_id, set(copies))
    entries = [
        (
            file.artifact_id,
            _library_file_line(
                file,
                # The model can read a newer version than its copies hold.
                max(
                    (
                        version
                        for version in (
                            seen.get(file_id),
                            *(copy.base_version for copy in confirmed),
                        )
                        if version is not None
                    ),
                    default=None,
                ),
                copies=confirmed if vm else [],
            ),
        )
        for file_id, file_copies in copies.items()
        if (file := newest.get(file_id)) is not None
        # Nobody knows which bytes a pending copy holds.
        for confirmed in [[copy for copy in file_copies if not copy.is_pending]]
    ]
    listed = set(copies)
    for chat_file in working:
        file = newest.get(chat_file.file_id)
        if file is None or chat_file.file_id in listed:
            continue
        listed.add(chat_file.file_id)
        entries.append(
            (
                file.artifact_id,
                _library_file_line(file, chat_file.seen_version, copies=[]),
            )
        )
    entries += [
        (file.artifact_id, _library_file_line(file, made.version, copies=[]))
        for made in reversed(published)
        if made.artifact_id is not None
        and made.artifact_id not in listed
        and (file := newest.get(made.artifact_id)) is not None
    ]
    if not entries:
        return None
    found = len(entries)
    entries = _within_list_limits(entries)
    lines = [line for _, line in entries]
    if len(entries) < found:
        lines.append(LIBRARY_FILES_MORE_LINE.format(count=found - len(entries)))
    return _LibraryFilesSection(
        prompt=LIBRARY_FILES_PROMPT.format(
            lines="\n".join(lines),
            copy_field=LIBRARY_FILES_COPY_FIELD if vm else "",
            copy_rule=LIBRARY_FILES_COPY_RULE if vm else "",
        ),
        stored_file_ids=frozenset(
            get_version_stored_file_ids(
                db_session,
                [artifact_id for artifact_id, _ in entries if artifact_id is not None],
            )
        ),
    )


def _within_list_limits(
    entries: Sequence[tuple[UUID | None, str]],
) -> list[tuple[UUID | None, str]]:
    """The first entries that the file count and character limits hold."""
    kept: list[tuple[UUID | None, str]] = []
    chars = 0
    for entry in entries[:SESSION_FILE_LIST_MAX_FILES]:
        chars += len(entry[1]) + 1
        if chars > SESSION_FILE_LIST_MAX_CHARS:
            break
        kept.append(entry)
    return kept


def _newer(file: PublishedFileView, version: int | None) -> str:
    return (
        ""
        if file.version is None or (version is not None and file.version <= version)
        else LIBRARY_PATH_NEWER.format(newest=file.version)
    )


def _library_file_line(
    file: PublishedFileView, version: int | None, *, copies: Sequence[Checkout]
) -> str:
    """`copies`: the confirmed VM copies, the latest first."""
    shown = "; ".join(
        LIBRARY_FILE_COPY.format(
            path=copy.vm_path,
            version=""
            if copy.base_version == version
            else LIBRARY_FILE_COPY_VERSION.format(version=copy.base_version),
        )
        for copy in copies[:MAX_LISTED_COPIES]
    )
    return LIBRARY_FILE_LINE.format(
        name=file.name,
        file_id=file.artifact_id,
        version=LIBRARY_FILE_NOT_READ if version is None else f"version {version}",
        newer=_newer(file, version),
        copy=f": {shown}" if shown else "",
    )


def _session_file_lines(files: Sequence[SessionFile]) -> str | None:
    """The list of `files` for the prompt, or None when it is over the file
    count or character budget."""
    if len(files) > SESSION_FILE_LIST_MAX_FILES:
        return None
    file_lines = "\n".join(file.prompt_line() for file in files)
    return file_lines if len(file_lines) <= SESSION_FILE_LIST_MAX_CHARS else None


def session_files_fit_in_prompt(files: Sequence[SessionFile]) -> bool:
    """Whether the prompt can list `files`, not only their count."""
    return _session_file_lines(files) is not None


def convert_loaded_files_to_chat_files(
    loaded_files: list[ChatLoadedFile],
) -> list[ChatFile]:
    """Expose attachments to tools without loading their bytes."""
    chat_files: list[ChatFile] = []
    for loaded_file in loaded_files:
        filename = loaded_file.filename or f"file_{loaded_file.file_id}"
        chat_files.append(
            ChatFile.lazy_from_filename(
                filename=filename,
                loader=lambda lf=loaded_file: lf.content,
                file_id=loaded_file.file_id,
            )
        )
    return chat_files


def resolve_context_user_files(
    persona: Persona,
    project_id: int | None,
    user_id: UUID | None,
    db_session: Session,
) -> ContextUserFiles:
    agent = list(persona.user_files) if persona.id != DEFAULT_PERSONA_ID else []
    seen = {user_file.id for user_file in agent}
    project: list[UserFile] = []
    for user_file in (
        get_user_files_from_project(
            project_id=project_id, user_id=user_id, db_session=db_session
        )
        if project_id
        else []
    ):
        if user_file.id not in seen:
            seen.add(user_file.id)
            project.append(user_file)
    return ContextUserFiles(project=project, agent=agent)


def place_chat_files(
    uploads: Sequence[UserFile],
    context_files: ContextUserFiles,
    descriptors: Sequence[FileDescriptor],
) -> PlacedChatFiles:
    """The chat files in the chat's sandbox, with their paths relative to the
    chat's working directory: the chat's uploads (on every branch) in
    attachments/, the project's and the agent's files in
    attachments/project/ and attachments/agent/, and the files that tools
    returned in earlier turns (the tool output among `descriptors`, the
    chat's file descriptors) in attachments/tools/.

    Each file's name in its directory is `chat_file_name`'s."""
    vm_chat_files: list[VmChatFile] = []
    upload_paths: dict[str, str] = {}
    for directory, user_files in (
        (CHAT_FILES_DIR, uploads),
        (PROJECT_FILES_DIR, context_files.project),
        (AGENT_FILES_DIR, context_files.agent),
    ):
        for user_file in user_files:
            file_id = user_file.file_id
            path = f"{directory}/{chat_file_name(file_id, user_file.name)}"
            vm_chat_files.append(VmChatFile(file_id=file_id, path=path))
            if directory == CHAT_FILES_DIR:
                upload_paths[file_id] = path
    tool_files = {
        descriptor["id"]: descriptor.get("name")
        for descriptor in descriptors
        if descriptor.get("tool_output")
    }
    vm_chat_files.extend(
        VmChatFile(
            file_id=file_id, path=f"{TOOL_FILES_DIR}/{chat_file_name(file_id, name)}"
        )
        for file_id, name in tool_files.items()
    )
    return PlacedChatFiles(files=vm_chat_files, upload_paths=upload_paths)


def _extract_text_from_in_memory_file(f: InMemoryChatFile) -> str | None:
    """Decode stored plaintext directly; parse original document bytes otherwise."""
    try:
        if f.file_type == ChatFileType.PLAIN_TEXT:
            return f.content.decode("utf-8", errors="ignore").replace("\x00", "")

        text_content = extract_file_text(
            file=io.BytesIO(f.content),
            file_name=f.filename or "",
            break_on_unprocessable=False,
        )
        return text_content or None
    except Exception:
        logger.warning("Failed to extract text from file %s", f.file_id, exc_info=True)
        return None


def extract_context_files(
    user_files: list[UserFileMetadata],
    llm_max_context_window: int,
    reserved_token_count: int,
    # Because the tokenizer is a generic tokenizer, the token count may be incorrect.
    # to account for this, the maximum context that is allowed for this function is
    # 60% of the LLM's max context window. The other benefit is that for projects with
    # more files, this makes it so that we don't throw away the history too quickly every time.
    max_llm_context_percentage: float = 0.6,
) -> ExtractedContextFiles:
    """Load user files into context if they fit; otherwise flag for search.

    The caller is responsible for deciding *which* user files to pass in
    (project files, persona files, etc.).  This function only cares about
    the all-or-nothing fit check and the actual content loading.
    """
    # TODO(yuhong): I believe this is not handling all file types correctly.

    if not user_files:
        return ExtractedContextFiles(
            file_texts=[],
            image_files=[],
            use_as_search_filter=False,
            total_token_count=0,
            file_metadata=[],
            uncapped_token_count=None,
        )

    # Aggregate tokens for the file content that will be added
    # Skip tokens for those with metadata only
    aggregate_tokens = sum(
        uf.token_count or 0
        for uf in user_files
        if not mime_type_to_chat_file_type(uf.file_type).use_metadata_only()
    )
    max_actual_tokens = (
        llm_max_context_window - reserved_token_count
    ) * max_llm_context_percentage

    if aggregate_tokens >= max_actual_tokens:
        use_as_search_filter = not DISABLE_VECTOR_DB
        if DISABLE_VECTOR_DB:
            overflow_tool_metadata = [_build_tool_metadata(uf) for uf in user_files]
        else:
            # Search cannot find files that skipped indexing, so list them.
            overflow_tool_metadata = [
                _build_tool_metadata(uf)
                for uf in user_files
                if mime_type_to_chat_file_type(uf.file_type).use_metadata_only()
                or uf.status == UserFileStatus.SKIPPED
            ]
        return ExtractedContextFiles(
            file_texts=[],
            image_files=[],
            use_as_search_filter=use_as_search_filter,
            total_token_count=0,
            file_metadata=[],
            uncapped_token_count=aggregate_tokens,
            file_metadata_for_tool=overflow_tool_metadata,
        )

    user_file_map = {uf.file_id: uf for uf in user_files}
    in_memory_files = load_in_memory_chat_files(
        user_files=user_files,
    )

    file_texts: list[str] = []
    image_files: list[ChatLoadedFile] = []
    file_metadata: list[ContextFileMetadata] = []
    tool_metadata: list[FileToolMetadata] = []
    total_token_count = 0

    for f in in_memory_files:
        uf = user_file_map.get(str(f.file_id))
        filename = f.filename or f"file_{f.file_id}"

        if f.file_type.use_metadata_only():
            # Metadata-only files are not injected as full text.
            # Only the metadata is provided, with LLM using tools
            if not uf:
                logger.error(
                    "File with id=%s in metadata-only path with no associated user file",
                    f.file_id,
                )
                continue
            tool_metadata.append(_build_tool_metadata(uf))
        elif f.file_type.is_text_file():
            text_content = _extract_text_from_in_memory_file(f)
            if not text_content:
                continue
            if not uf:
                logger.warning("No user file for file_id=%s", f.file_id)
                continue
            file_texts.append(text_content)
            file_metadata.append(
                ContextFileMetadata(
                    file_id=str(uf.id),
                    filename=filename,
                    file_content=text_content,
                )
            )
            if uf.token_count:
                total_token_count += uf.token_count
        elif f.file_type == ChatFileType.IMAGE:
            token_count = uf.token_count if uf and uf.token_count else 0
            total_token_count += token_count
            image_files.append(
                ChatLoadedFile(
                    file_id=f.file_id,
                    content=f.content,
                    file_type=f.file_type,
                    filename=f.filename,
                    content_text=None,
                    token_count=token_count,
                )
            )

    return ExtractedContextFiles(
        file_texts=file_texts,
        image_files=image_files,
        use_as_search_filter=False,
        total_token_count=total_token_count,
        file_metadata=file_metadata,
        uncapped_token_count=aggregate_tokens,
        file_metadata_for_tool=tool_metadata,
    )


def _build_tool_metadata(user_file: UserFileMetadata) -> FileToolMetadata:
    """Use the user-file ID that FileReaderTool accepts."""
    file_type = mime_type_to_chat_file_type(user_file.file_type)
    return build_file_context(
        tool_file_id=str(user_file.id),
        filename=user_file.name,
        file_type=file_type,
        approx_char_count=(user_file.token_count or 0) * APPROX_CHARS_PER_TOKEN,
    ).tool_metadata.model_copy(
        update={
            "indexed": user_file.status != UserFileStatus.SKIPPED,
        }
    )


def determine_search_params(
    persona_id: int,
    project_id: int | None,
    extracted_context_files: ExtractedContextFiles,
    *,
    code_mode: bool,
) -> SearchParams:
    """Search both file scopes when their combined contents exceed the prompt budget.

    Custom personas keep their search-tool policy. Default personas in projects
    enable search only when the project files need retrieval. In code mode a
    default persona's project chat always searches its project, so its tools
    stay the same for the whole chat; whether the files fit decides only what
    the prompt carries.
    """
    is_custom_persona = persona_id != DEFAULT_PERSONA_ID

    project_id_filter: int | None = None
    persona_id_filter: int | None = None
    if extracted_context_files.use_as_search_filter:
        project_id_filter = project_id
        if is_custom_persona:
            persona_id_filter = persona_id

    search_usage = SearchToolUsage.AUTO
    if not is_custom_persona and project_id and code_mode:
        project_id_filter = project_id
        search_usage = SearchToolUsage.ENABLED
    elif not is_custom_persona and project_id:
        has_context_files = bool(extracted_context_files.uncapped_token_count)
        files_loaded_in_context = bool(extracted_context_files.file_texts)

        if extracted_context_files.use_as_search_filter:
            search_usage = SearchToolUsage.ENABLED
        elif files_loaded_in_context or not has_context_files:
            search_usage = SearchToolUsage.DISABLED

    return SearchParams(
        project_id_filter=project_id_filter,
        persona_id_filter=persona_id_filter,
        search_usage=search_usage,
    )


def build_file_context(
    tool_file_id: str,
    filename: str,
    file_type: ChatFileType,
    content_text: str | None = None,
    token_count: int = 0,
    approx_char_count: int | None = None,
    content_pending: bool = False,
    indexed: bool = True,
    vm_path: str | None = None,
) -> FileContextResult:
    """Build file content and tool metadata with the same file ID. `vm_path`:
    the file's path in the chat's sandbox, if it has one."""
    in_vm = "" if vm_path is None else f"\nIn the VM: {vm_path}"
    if file_type.use_metadata_only():
        message_text: str = (
            f"File: {filename} (id={tool_file_id}){in_vm}\n"
            "Use the read_file tool to access this file's contents."
            if DISABLE_VECTOR_DB
            else f"File: {filename}{in_vm}\n"
            "This file's contents are not included here. Use your available "
            "tools to read it. Do not guess the contents and do not search "
            "the web for this file."
        )
        message = UserMessage(
            content=message_text,
            metadata=PromptMetadata(
                token_count=max(1, len(message_text) // 4), file_id=tool_file_id
            ),
        )
    elif not (content_text or "").strip():
        # An empty file block gives the model nothing to go on, and it tends
        # to invent workarounds (search the web for the document, guess its
        # contents). Say explicitly why there is no content.
        notice = (
            CONTENT_PENDING_NOTICE if content_pending else CONTENT_UNAVAILABLE_NOTICE
        )
        message_text = f"File: {filename}{in_vm}\n{notice}\nEnd of File"
        message = UserMessage(
            content=message_text,
            metadata=PromptMetadata(
                token_count=max(1, len(message_text) // 4), file_id=tool_file_id
            ),
        )
    else:
        message_text = f"File: {filename}{in_vm}\n{content_text or ''}\nEnd of File"
        message = UserMessage(
            content=message_text,
            metadata=PromptMetadata(
                token_count=token_count + len(in_vm) // APPROX_CHARS_PER_TOKEN,
                file_id=tool_file_id,
                compaction_text=f"Attached file: {filename} (id={tool_file_id})."
                + ("" if vm_path is None else f" In the VM: {vm_path}.")
                + " Contents omitted from summary input.",
            ),
        )

    metadata = FileToolMetadata(
        file_id=tool_file_id,
        filename=filename,
        approx_char_count=(
            approx_char_count
            if approx_char_count is not None
            else len(content_text or "")
        ),
        indexed=indexed,
    )

    return FileContextResult(message=message, tool_metadata=metadata)


def _load_chat_file(
    file_descriptor: FileDescriptor,
    token_count: int,
    content_pending: bool,
    include_text: bool = True,
    indexed: bool = True,
) -> ChatLoadedFile:
    """Build a ChatLoadedFile whose raw ``content`` bytes are loaded lazily.

    Chat sessions accumulate hundreds of files over time, and a new message
    sent in such a session previously triggered an unbounded parallel fan-out
    of full-bytes-into-memory reads, the vast majority of which were
    immediately discarded by chat-history truncation. We now defer the raw
    bytes read until something downstream actually accesses ``.content`` —
    typically only a handful of files survive truncation per turn.

    ``content_text`` (used for LLM context injection) and ``token_count``
    remain eager because they're cheap: the cached-plaintext store hit avoids
    reading the original bytes entirely on the common path, and token_count
    is supplied by the caller from a batch DB lookup.
    """
    file_id = file_descriptor["id"]
    file_type = ChatFileType(file_descriptor["type"])
    filename = file_descriptor.get("name")
    user_file_id_str = file_descriptor.get("user_file_id", "")

    # Extract text content if it's a text file type (not an image). The
    # cached-plaintext path avoids reading the original bytes on the steady
    # state; only the cache miss branch opens the binary stream.
    content_text: str | None = None
    if include_text and file_type.is_text_file():

        def _extract() -> str:
            # Only invoked on cache miss; bytes-read happens here, not upfront.
            file_io = get_default_file_store().read_file(file_id, mode="b")
            return extract_file_text(
                file=file_io,
                file_name=filename or "",
                break_on_unprocessable=False,
            )

        # Use the user_file_id as cache key when available (matches what
        # the celery indexing worker stores), otherwise fall back to the
        # file store id (covers tool-generated files, etc.).
        cache_key = user_file_id_str or file_id

        try:
            # While the worker is still processing, don't store the inline
            # extraction under its key: the worker's canonical plaintext (which
            # may include image captions) should be what later turns read.
            content_text = get_or_extract_plaintext(
                plaintext_file_name_for_id(cache_key),
                _extract,
                store_on_miss=not content_pending,
            )
        except Exception as e:
            logger.warning(
                "Failed to retrieve content for file %s: %s",
                file_id,
                str(e),
            )

    def _load_content() -> bytes:
        # Chat messages keep file references in their JSONB `files` column, but
        # user-file deletion does not scrub those references — a file in the
        # history may no longer exist in the file store. Since this loader runs
        # lazily (on first `.content` access, often mid-LLM-flow), a raised
        # exception here would kill the whole send-message request, so degrade
        # to empty content instead. Deletion is expected and logs at warning;
        # anything else (e.g. transient object-store failure) logs at error so
        # outages remain distinguishable in alerting.
        try:
            return get_default_file_store().read_file(file_id, mode="b").read()
        except FileRecordNotFoundError:
            logger.warning(
                "Chat file %s no longer exists (deleted after being referenced "
                "in chat history); substituting empty content",
                file_id,
            )
            return b""
        except Exception:
            logger.error(
                "Unexpected error loading content for chat file %s; "
                "substituting empty content",
                file_id,
                exc_info=True,
            )
            return b""

    return ChatLoadedFile.lazy_loaded(
        file_id=file_id,
        file_type=file_type,
        filename=filename,
        content_text=content_text,
        token_count=token_count,
        loader=_load_content,
        content_pending=content_pending,
        indexed=indexed,
    )


_MAX_PARALLEL_CHAT_FILE_LOADS = 16


def load_chat_files(
    inputs: list[ChatFileInput], *, text_file_ids: set[str] | None = None
) -> list[ChatLoadedFile]:
    """Load selected attachment text; keep every file available through lazy byte reads."""
    if text_file_ids is not None and not text_file_ids:
        return [
            _load_chat_file(
                item.descriptor,
                item.token_count,
                item.content_pending,
                False,
                item.indexed,
            )
            for item in inputs
        ]
    # Raw bytes are loaded lazily. Even so, cap fan-out so a session with
    # hundreds of files cannot start hundreds of concurrent storage reads.
    # The shared parallel helper erases each callable's return type.
    return cast(
        list[ChatLoadedFile],
        run_functions_tuples_in_parallel(
            [
                (
                    _load_chat_file,
                    (
                        item.descriptor,
                        item.token_count,
                        item.content_pending,
                        text_file_ids is None or item.descriptor["id"] in text_file_ids,
                        item.indexed,
                    ),
                )
                for item in inputs
            ],
            max_workers=_MAX_PARALLEL_CHAT_FILE_LOADS,
        ),
    )
