import os

CHAT_RESPONSE_WAIT_TIMEOUT_S = 3600

NUM_RETURNED_HITS = 50

MAX_CHUNKS_FED_TO_CHAT = int(os.environ.get("MAX_CHUNKS_FED_TO_CHAT") or 25)

MAX_LLM_CYCLES: int = int(os.environ.get("MAX_LLM_CYCLES") or 30)
CODE_MODE_MAX_LLM_CYCLES: int = max(MAX_LLM_CYCLES, 100)

DOC_TIME_DECAY = float(os.environ.get("DOC_TIME_DECAY") or 0.5)
CONTEXT_CHUNKS_ABOVE = int(os.environ.get("CONTEXT_CHUNKS_ABOVE") or 1)
CONTEXT_CHUNKS_BELOW = int(os.environ.get("CONTEXT_CHUNKS_BELOW") or 1)
LLM_SOCKET_READ_TIMEOUT = int(os.environ.get("LLM_SOCKET_READ_TIMEOUT") or "60")
LLM_INVOKE_TIMEOUT_S = LLM_SOCKET_READ_TIMEOUT
IMAGE_SUMMARIZATION_TIMEOUT = int(
    os.environ.get("IMAGE_SUMMARIZATION_TIMEOUT") or "300"
)
CONTEXTUAL_RAG_LLM_TIMEOUT = int(os.environ.get("CONTEXTUAL_RAG_LLM_TIMEOUT") or "180")
# Max silent gap before the chat stream emits a keepalive packet; must stay below
# the smallest proxy idle timeout in front (ALBs default to 60s).
CHAT_HEARTBEAT_INTERVAL_S = int(os.environ.get("CHAT_HEARTBEAT_INTERVAL_S") or "15")
LLM_FIRST_CHUNK_MAX_RETRIES = max(
    0, int(os.environ.get("LLM_FIRST_CHUNK_MAX_RETRIES") or "2")
)
DR_REPORT_LLM_TIMEOUT_S = int(os.environ.get("DR_REPORT_LLM_TIMEOUT_S") or "60")
SECONDARY_LLM_FLOW_TIMEOUT_S = int(
    os.environ.get("SECONDARY_LLM_FLOW_TIMEOUT_S") or "60"
)
CHAT_STREAM_BUFFER_TTL_S = int(os.environ.get("CHAT_STREAM_BUFFER_TTL_S") or 3600)
CHAT_STREAM_BUFFER_DONE_TTL_S = int(
    os.environ.get("CHAT_STREAM_BUFFER_DONE_TTL_S") or 600
)
CHAT_STREAM_BUFFER_MAX_BYTES = int(
    os.environ.get("CHAT_STREAM_BUFFER_MAX_BYTES") or 16 * 1024 * 1024
)
CHAT_RESUME_POLL_INTERVAL_S = float(
    os.environ.get("CHAT_RESUME_POLL_INTERVAL_S") or 0.2
)
HYBRID_ALPHA = max(0, min(1, float(os.environ.get("HYBRID_ALPHA") or 0.5)))
TITLE_CONTENT_RATIO = max(
    0, min(1, float(os.environ.get("TITLE_CONTENT_RATIO") or 0.10))
)

STOP_STREAM_PAT = os.environ.get("STOP_STREAM_PAT") or None

HARD_DELETE_CHATS = os.environ.get("HARD_DELETE_CHATS", "").lower() == "true"

NUM_INTERNET_SEARCH_RESULTS = int(os.environ.get("NUM_INTERNET_SEARCH_RESULTS") or 10)
NUM_INTERNET_SEARCH_CHUNKS = int(os.environ.get("NUM_INTERNET_SEARCH_CHUNKS") or 50)

USE_SEMANTIC_KEYWORD_EXPANSIONS_BASIC_SEARCH = (
    os.environ.get("USE_SEMANTIC_KEYWORD_EXPANSIONS_BASIC_SEARCH", "false").lower()
    == "true"
)

COMPRESSION_TRIGGER_RATIO = float(os.environ.get("COMPRESSION_TRIGGER_RATIO", "0.75"))

SKIP_DEEP_RESEARCH_CLARIFICATION = (
    os.environ.get("SKIP_DEEP_RESEARCH_CLARIFICATION", "false").lower() == "true"
)

CHAT_EXECUTION_TIMEOUT_S = 3600


CODE_MODE_ENABLED = os.environ.get("CODE_MODE_ENABLED", "false").lower() == "true"
DISABLE_POSTGRES_QUERY_TOOL = (
    os.environ.get("DISABLE_POSTGRES_QUERY_TOOL", "false").lower() == "true"
)
DISABLE_POSTGRES_QUERY_CONTENT_FILTER = (
    os.environ.get("DISABLE_POSTGRES_QUERY_CONTENT_FILTER", "false").lower() == "true"
)
