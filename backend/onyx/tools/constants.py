"""Tool names, IDs, and invocation limits."""

from onyx.llm.constants import APPROX_CHARS_PER_TOKEN

PYTHON_TOOL_NAME = "run_python"
# The URL reading tool's names (open_url/open_url_tool.py OPEN_URL_SHAPES).
# Its tool row keeps the name open_url whatever the model calls it.
OPEN_URL_TOOL_NAME = "open_url"
WEB_FETCH_TOOL_NAME = "web_fetch"

SEARCH_TOOL_ID = "SearchTool"
IMAGE_GENERATION_TOOL_ID = "ImageGenerationTool"
WEB_SEARCH_TOOL_ID = "WebSearchTool"
OPEN_URL_TOOL_ID = "OpenURLTool"
FILE_READER_TOOL_ID = "FileReaderTool"
MEMORY_TOOL_ID = "MemoryTool"

FILE_READER_TOOL_NAME = "read_file"

EXECUTE_CODE_TOOL_NAME = "execute_code"
SEARCH_PLUGINS_TOOL_NAME = "search_plugins"
WAIT_TOOL_NAME = "wait"
POLL_TOOL_NAME = "poll"
EXEC_COMMAND_TOOL_NAME = "exec_command"
BASH_TOOL_NAME = "bash"
WRITE_STDIN_TOOL_NAME = "write_stdin"
SPAWN_AGENT_TOOL_NAME = "spawn_agent"
AGENT_TOOL_NAME = "agent"
SEND_MESSAGE_TOOL_NAME = "send_message"
# Only the server calls it, in the first step of a turn whose question names
# agents with `@` (subagents/mention_tools.py).
ASK_MENTIONED_AGENT_TOOL_NAME = "ask_mentioned_agent"
# The ID prefix of the server's own calls of ASK_MENTIONED_AGENT_TOOL_NAME; a
# model's call of it has another ID and is refused.
SCRIPTED_MENTION_CALL_PREFIX = "onyx_mention_"
END_TURN_TOOL_NAME = "end_turn"
WAIT_AGENT_TOOL_NAME = "wait_agent"
WAIT_AGENTS_TOOL_NAME = "wait_agents"
LIST_AGENTS_TOOL_NAME = "list_agents"
INTERRUPT_AGENT_TOOL_NAME = "interrupt_agent"
SKILLS_LIST_TOOL_NAME = "skills_list"
LIST_FILES_TOOL_NAME = "list_files"
SKILLS_READ_TOOL_NAME = "skills_read"
SKILL_TOOL_NAME = "skill"
LOAD_SKILL_TOOL_NAME = "load_skill"
# The skill authoring tools: one read tool for every family, and the file
# change tools in each family's shape (skill_apply_patch, or skill_edit and
# skill_write for Claude models).
SKILL_FILES_TOOL_NAME = "skill_files"
SKILL_APPLY_PATCH_TOOL_NAME = "skill_apply_patch"
SKILL_EDIT_TOOL_NAME = "skill_edit"
SKILL_WRITE_TOOL_NAME = "skill_write"
ASK_USER_QUESTION_TOOL_NAME = "ask_user_question"
REQUEST_USER_INPUT_TOOL_NAME = "request_user_input"
CRON_CREATE_TOOL_NAME = "CronCreate"
CRON_LIST_TOOL_NAME = "CronList"
CRON_DELETE_TOOL_NAME = "CronDelete"
AUTOMATIONS_CREATE_TOOL_NAME = "automations_create"
AUTOMATIONS_UPDATE_TOOL_NAME = "automations_update"
AUTOMATIONS_PEEK_TOOL_NAME = "automations_peek"
AUTOMATIONS_RUN_NOW_TOOL_NAME = "automations_run_now"
# Tools that Onyx no longer offers. Saved chats hold their calls: a visual,
# and the guide that a model of each family read before it drew one.
SHOW_WIDGET_TOOL_NAME = "show_widget"
WIDGET_GUIDE_TOOL_NAMES = frozenset({"read_me", "read_widget_guide"})

INTERNAL_SEARCH_TOOL_NAME = "internal_search"
WEB_SEARCH_TOOL_NAME = "web_search"
POSTGRES_TOOL_NAME = "postgres_query"

# The tools an agent definition can name (`onyx.skills.models.AgentDefinition`):
# the built-in tools that a chat subagent can have. A name of one tool
# family selects that tool in every family.
AGENT_DEFINITION_TOOL_NAMES = frozenset(
    {
        INTERNAL_SEARCH_TOOL_NAME,
        WEB_SEARCH_TOOL_NAME,
        OPEN_URL_TOOL_NAME,
        WEB_FETCH_TOOL_NAME,
        FILE_READER_TOOL_NAME,
        POSTGRES_TOOL_NAME,
        EXEC_COMMAND_TOOL_NAME,
        BASH_TOOL_NAME,
        WRITE_STDIN_TOOL_NAME,
        SPAWN_AGENT_TOOL_NAME,
        AGENT_TOOL_NAME,
        SEND_MESSAGE_TOOL_NAME,
        LIST_AGENTS_TOOL_NAME,
        INTERRUPT_AGENT_TOOL_NAME,
        SKILLS_LIST_TOOL_NAME,
        SKILLS_READ_TOOL_NAME,
        SKILL_TOOL_NAME,
        LOAD_SKILL_TOOL_NAME,
    }
)

FILE_READER_MAX_CHARS = 16000

# The code mode group of read_file and list_files.
CHAT_FILES_NAMESPACE = "chat_files"
CHAT_FILES_NAMESPACE_DESCRIPTION = (
    "List the files of this chat and read them: files that the user attached "
    "and files that tools returned."
)

DEFAULT_MAX_OUTPUT_CHARS = 40_000
MAX_OUTPUT_CHARS = 160_000
DEFAULT_MAX_OUTPUT_TOKENS = DEFAULT_MAX_OUTPUT_CHARS // APPROX_CHARS_PER_TOKEN
MAX_OUTPUT_TOKENS_DESCRIPTION = (
    "Token budget for the output this call returns; longer output is cut in the "
    f"middle. Defaults to {DEFAULT_MAX_OUTPUT_TOKENS} tokens, at most "
    f"{MAX_OUTPUT_CHARS // APPROX_CHARS_PER_TOKEN}."
)
