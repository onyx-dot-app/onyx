"""Start the sandbox VM and Chrome while the first inference runs."""

import re
from threading import Event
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
SITE_CHECK_SECONDS = 15.0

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
        self._starting = Event()
        self._future = start_thread_future(
            lambda: self._prepare(turn, parent), name="sandbox-browser-start"
        )

    def _prepare(self, turn: "SandboxTurn", parent: CancellationSignal) -> None:
        # A stopped warm-up ends quietly: a resumed call or a background agent
        # can still join it and then start the browser itself.
        with parent.on_cancel(self._stop.cancel), cancellation_scope(self._stop):
            try:
                ref = turn.sandbox_ref()
                # The lookup can outlast the turn: a stopped turn starts no VM.
                self._stop.check()
                self._starting.set()
                # The site's normal sign-in check also starts the VM and Chrome.
                # It takes no turn mark: only the work that the mark protects
                # (the turn's tool calls) renews and clears it.
                turn.sandbox.browser_call(
                    ref, "site", {}, timeout_seconds=SITE_CHECK_SECONDS
                )
            except (Exception, AgentCancelled):
                logger.debug("Browser warm-up ended early", exc_info=True)

    def join(self) -> None:
        """Let a warm-up that is starting the VM finish before a browser call
        uses the same VM. A warm-up that still looks up the sandbox does
        nothing the call cannot do itself."""
        if not self._starting.is_set():
            return
        try:
            wait_for_future(self._future, _STARTUP_WAIT_SECONDS, current_cancellation())
        except Exception:
            # The call that follows starts the browser itself.
            pass

    def wait(self, timeout: float) -> None:
        """Wait for the warm-up to end, also when it ended early."""
        self._future.result(timeout=timeout)

    def stop(self) -> None:
        self._stop.cancel()
