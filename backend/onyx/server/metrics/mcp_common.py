from enum import Enum


class MCPToolCallStatus(str, Enum):
    SUCCESS = "success"
    AUTH_ERROR = "auth_error"
    ERROR = "error"
    CANCELLED = "cancelled"
    # The server answered with a form for the user; the call is not done.
    INPUT_REQUIRED = "input_required"
