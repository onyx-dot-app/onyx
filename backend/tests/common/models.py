"""Models that live tests and CI use. Change them here, not in each test."""

CI_OPENAI_MODEL = "gpt-6-luna"
# A second live model, for tests that need two models from one provider.
CI_OPENAI_SECOND_MODEL = "gpt-5.6-luna"
CI_ANTHROPIC_MODEL = "claude-haiku-4-5"
