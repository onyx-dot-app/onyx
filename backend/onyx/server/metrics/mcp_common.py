from enum import Enum


class MCPToolCallStatus(str, Enum):
    SUCCESS = "success"
    AUTH_ERROR = "auth_error"
    ERROR = "error"
    CANCELLED = "cancelled"
    # The server asked the user for input; the call continues after the answer.
    INPUT_REQUIRED = "input_required"
