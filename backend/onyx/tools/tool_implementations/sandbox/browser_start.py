"""Start the sandbox VM and Chrome while the first inference runs."""

import re
from collections.abc import Callable
from typing import TYPE_CHECKING

from onyx.llm.cancellation import (
    CancellationSignal,
    cancellation_scope,
    current_cancellation,
    wait_for_future,
)
from onyx.tools.tool_implementations.sandbox.errors import tool_error
from onyx.utils.logger import setup_logger
from onyx.utils.threadpool_concurrency import start_thread_future

if TYPE_CHECKING:
    from onyx.tools.tool_implementations.sandbox.turn import SandboxTurn

logger = setup_logger()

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
        with parent.on_cancel(self._stop.cancel), cancellation_scope(self._stop):
            self._stop.check()
            try:
                # The site's normal sign-in check also starts the VM and Chrome.
                turn.sandbox.browser_call(
                    turn.start_call(), "site", {}, timeout_seconds=15
                )
            except Exception:
                logger.debug("Browser warm-up failed", exc_info=True)

    def join(self, timeout_seconds: float) -> None:
        """Let the warm-up finish before a browser call uses the same VM."""
        try:
            wait_for_future(self._future, timeout_seconds, current_cancellation())
        except TimeoutError as error:
            raise tool_error(
                "Browser startup timed out. Check browser_status before retrying."
            ) from error
        except Exception:
            # The call that follows starts the browser itself.
            pass

    def stop(self, on_stopped: Callable[[], None]) -> None:
        # The worker can still be acquiring the turn lease. End it after the
        # worker exits without blocking the final response on VM placement.
        self._stop.cancel()
        self._future.add_done_callback(lambda _: on_stopped())
