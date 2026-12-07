"""The plugin hooks of a chat turn's own events (Claude Code hook spec).

Before a new root agent starts a turn for a user message, SessionStart
(``source: "startup"``, on the chat's first turn) and UserPromptSubmit run. A
hook can block the message, and the turn then fails with the hook's reason
before the model runs, or add context that the model gets for the turn. The
root keeps the turn's hooks for its Stop hooks (``ChatFeature``).

A turn that Onyx resumes (after an approval) runs neither event again.
"""

from collections.abc import Sequence

from onyx.chat.agent import ChatFeature
from onyx.chat.models import ChatTurnSetup
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.llm.cancellation import CancellationSignal, cancellation_scope
from onyx.llm.models import UserMessage
from onyx.skills.models import ActivePluginHook
from onyx.tools.plugin_hooks import (
    SESSION_START,
    TURN_EVENTS,
    USER_PROMPT_SUBMIT,
    TurnPluginHooks,
    prompt_hook_outcome,
)


def run_turn_start_hooks(
    setup: ChatTurnSetup,
    hooks: Sequence[ActivePluginHook],
    feature: ChatFeature,
    cancellation: CancellationSignal,
) -> None:
    """Run the SessionStart and UserPromptSubmit hooks of a new turn for a
    user message, from the user's active plugin ``hooks``, and give the root
    its Stop hooks. Raises OnyxError (QUERY_REJECTED) when a hook blocks the
    message."""
    if not any(hook.hook.event in TURN_EVENTS for hook in hooks):
        return
    turn_hooks = TurnPluginHooks(hooks, feature.sandbox_turn)
    feature.plugin_hooks = turn_hooks
    context: list[str] = []
    try:
        with cancellation_scope(cancellation):
            if not setup.messages and setup.checkpoint is None:
                # As in Claude Code, SessionStart cannot block: it only adds
                # context.
                started = prompt_hook_outcome(
                    turn_hooks.run(
                        SESSION_START, {"source": "startup"}, match="startup"
                    )
                )
                context += started.context
            submitted = prompt_hook_outcome(
                turn_hooks.run(
                    USER_PROMPT_SUBMIT, {"prompt": _prompt(setup)}, match=None
                )
            )
        if submitted.block_reason is not None:
            raise OnyxError(
                OnyxErrorCode.QUERY_REJECTED,
                f"A plugin hook blocked this message: {submitted.block_reason}",
            )
    except BaseException:
        # The agent does not start, so its drain does not end the sandbox
        # turn that the hooks started.
        if feature.sandbox_turn is not None:
            feature.sandbox_turn.end()
        raise
    context += submitted.context
    if context:
        feature.additional_context = "\n\n".join(
            part for part in (feature.additional_context, *context) if part
        )


def _prompt(setup: ChatTurnSetup) -> str:
    """The question that the model gets this turn: the last user message of
    the turn's input, after query processing; the request's text when there
    is none."""
    question = next(
        (
            message.text
            for message in reversed(setup.input_messages)
            if isinstance(message, UserMessage)
        ),
        None,
    )
    return question if question is not None else setup.new_msg_req.message
