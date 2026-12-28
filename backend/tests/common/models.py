"""Models that live tests and CI use. Change them here, not in each test."""

CI_OPENAI_MODEL = "gpt-6-luna"
CI_ANTHROPIC_MODEL = "claude-haiku-4-5"
# Eager tool input streaming needs Claude 4.6 or later.
CI_ANTHROPIC_EAGER_STREAMING_MODEL = "claude-sonnet-5-5"
