"""Start the sandbox VM and Chrome while the first inference runs."""

import re
from typing import TYPE_CHECKING

from onyx.llm.cancellation import (
    AgentCancelled,
    CancellationSignal,
    cancellation_scope,
    current_cancellation,
    wait_for_future,
)
from onyx.utils.logger import setup_logger
from onyx.utils.threadpool_concurrency import start_thread_future

if TYPE_CHECKING:
    from onyx.tools.tool_implementations.sandbox.turn import SandboxTurn

logger = setup_logger()

# VM startup is outside a call's budget, as on the path without a warm-up.
_STARTUP_WAIT_SECONDS = 300

# Only a direct browser request at the start of the user's own message.
_REQUEST = re.compile(
    r"^(?:please\s+)?(?:(?:open|visit|navigate to|go to) https?://"
    r"|(?:use|open|launch) (?:the |your )?(?:sandbox )?browser\b)",
    re.IGNORECASE,
)


def browser_requested(message: str) -> bool:
    return _REQUEST.match(message.strip()) is not None


class BrowserStart:
    def __init__(self, turn: "SandboxTurn", parent: CancellationSignal) -> None:
        self._stop = CancellationSignal()
        self._future = start_thread_future(
            lambda: self._prepare(turn, parent), name="sandbox-browser-start"
        )

    def _prepare(self, turn: "SandboxTurn", parent: CancellationSignal) -> None:
        # A stopped warm-up ends quietly: a resumed call or a background agent
        # can still join it and then start the browser itself.
        with parent.on_cancel(self._stop.cancel), cancellation_scope(self._stop):
            try:
                self._stop.check()
                # The site's normal sign-in check also starts the VM and Chrome.
                turn.sandbox.browser_call(
                    turn.start_warm_up_call(), "site", {}, timeout_seconds=15
                )
            except (Exception, AgentCancelled):
                logger.debug("Browser warm-up ended early", exc_info=True)

    def join(self) -> None:
        """Let the warm-up finish before a browser call uses the same VM."""
        try:
            wait_for_future(self._future, _STARTUP_WAIT_SECONDS, current_cancellation())
        except Exception:
            # The call that follows starts the browser itself.
            pass

    def stop(self) -> None:
        self._stop.cancel()
