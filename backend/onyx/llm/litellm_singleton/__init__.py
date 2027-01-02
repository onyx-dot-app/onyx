"""
Singleton module for litellm configuration.
This ensures litellm is configured exactly once when first imported.
All other modules should import litellm from here instead of directly.
"""

# The settings come first, because they decide how LiteLLM loads its model list.
import shared_configs.configs  # noqa: F401, I001
import litellm

from .config import initialize_litellm
from .monkey_patches import apply_monkey_patches

initialize_litellm()
apply_monkey_patches()

# Export the configured litellm module and model
__all__ = ["litellm"]
