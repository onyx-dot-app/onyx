def preload_litellm() -> None:
    """Import LiteLLM before the process serves requests or tasks.

    Code imports LiteLLM lazily, from many of its submodules. When two threads
    make the first import at the same time, LiteLLM's circular imports can
    deadlock: Python raises _DeadlockError or returns a partly initialized
    module, and each later LiteLLM import in that process fails.
    """
    import onyx.llm.litellm_singleton  # noqa: F401
