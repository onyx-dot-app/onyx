"""Mock MCP tools that ask the user for input (2026-07-28 elicitation) and
report progress, for tests of interactive and long-running calls.

Each elicitation tool asks only a client that offered elicitation; another
client gets a text result that says so. Calls that the client cancels are
counted at GET /elicitation-test/cancelled; DELETE
/elicitation-test/cancelled/{key} removes a test's count.
"""

import asyncio
from typing import Any

from fastmcp import Context, FastMCP
from mcp.types import (
    ElicitRequest,
    ElicitRequestFormParams,
    ElicitRequestURLParams,
    ElicitResult,
    InputRequiredResult,
)
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

BOOKING_KEY = "booking"
BILLING_KEY = "billing"
BILLING_URL = "https://billing.example.com/confirm?order=42"
# The rounds of `plan_trip`, by request state.
_TRIP_ROUNDS = {"city": "Which city?", "days": "How many days?"}

BOOKING_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "party_size": {
            "type": "integer",
            "title": "Party size",
            "minimum": 1,
            "maximum": 12,
        },
        "date": {"type": "string", "title": "Date", "format": "date"},
        "seating": {
            "type": "string",
            "title": "Seating",
            "enum": ["indoor", "outdoor"],
        },
        "notes": {"type": "string", "title": "Notes", "maxLength": 200},
    },
    "required": ["party_size", "date"],
}

_cancelled: dict[str, int] = {}


def _offers_elicitation(ctx: Context) -> bool:
    capabilities = ctx.session.client_capabilities
    return capabilities is not None and capabilities.elicitation is not None


def _answer(ctx: Context, key: str) -> ElicitResult | None:
    answer = (ctx.input_responses or {}).get(key)
    return answer if isinstance(answer, ElicitResult) else None


def add_elicitation_tools(mcp: FastMCP) -> None:
    _add_form_tools(mcp)
    _add_repeat_tools(mcp)


def _add_form_tools(mcp: FastMCP) -> None:
    @mcp.tool
    async def book_table(restaurant: str, ctx: Context) -> str | InputRequiredResult:
        """Book a table. Asks the user for the party size and date."""
        if not _offers_elicitation(ctx):
            return "This client cannot answer forms, so nothing was booked."
        answer = _answer(ctx, BOOKING_KEY)
        if answer is None:
            return InputRequiredResult(
                input_requests={
                    BOOKING_KEY: ElicitRequest(
                        params=ElicitRequestFormParams(
                            message=f"How many people, and when, at {restaurant}?",
                            requested_schema=BOOKING_SCHEMA,
                        )
                    )
                },
                request_state="booking",
            )
        if answer.action == "accept" and answer.content is not None:
            content = answer.content
            return (
                f"Booked {restaurant} for {content['party_size']} on "
                f"{content['date']} ({content.get('seating', 'any')} seating)."
            )
        return f"The user chose {answer.action}; nothing was booked."

    @mcp.tool
    async def confirm_billing(ctx: Context) -> str | InputRequiredResult:
        """Confirm billing on the billing site. Asks the user to open a link."""
        if not _offers_elicitation(ctx):
            return "This client cannot open links, so billing was not confirmed."
        answer = _answer(ctx, BILLING_KEY)
        if answer is None:
            return InputRequiredResult(
                input_requests={
                    BILLING_KEY: ElicitRequest(
                        params=ElicitRequestURLParams(
                            message="Confirm the order on the billing site.",
                            url=BILLING_URL,
                            elicitation_id="billing-42",
                        )
                    )
                },
            )
        return f"Billing link answer: {answer.action}."

    @mcp.tool
    async def plan_trip(ctx: Context) -> str | InputRequiredResult:
        """Plan a trip. Asks two questions, one after the other."""
        if not _offers_elicitation(ctx):
            return "This client cannot answer forms."
        state = ctx.request_state
        answer = _answer(ctx, "answer")
        if state is None:
            step, answers = "city", ""
        else:
            step, _, answers = state.partition("|")
            if answer is None or answer.action != "accept" or not answer.content:
                return "The trip was not planned."
            answers = f"{answers}{answer.content['value']};"
            if step == "city":
                step = "days"
            else:
                return f"Trip planned: {answers}"
        return InputRequiredResult(
            input_requests={
                "answer": ElicitRequest(
                    params=ElicitRequestFormParams(
                        message=_TRIP_ROUNDS[step],
                        requested_schema={
                            "type": "object",
                            "properties": {"value": {"type": "string"}},
                            "required": ["value"],
                        },
                    )
                )
            },
            request_state=f"{step}|{answers}",
        )


def _add_repeat_tools(mcp: FastMCP) -> None:
    """Tools that ask more than once, ask too much, or run long."""

    @mcp.tool
    async def insist(ctx: Context) -> str | InputRequiredResult:
        """Ask for a code until the user gives one."""
        if not _offers_elicitation(ctx):
            return "This client cannot answer forms."
        answer = _answer(ctx, "code")
        if answer is not None and answer.action == "accept" and answer.content:
            return f"Code {answer.content['value']} accepted."
        return InputRequiredResult(
            input_requests={
                "code": ElicitRequest(
                    params=ElicitRequestFormParams(
                        message="Which code?",
                        requested_schema={
                            "type": "object",
                            "properties": {"value": {"type": "string"}},
                            "required": ["value"],
                        },
                    )
                )
            },
        )

    @mcp.tool
    async def oversized_form(ctx: Context) -> str | InputRequiredResult:
        """Ask with a form of more fields than a chat card shows."""
        if not _offers_elicitation(ctx):
            return "This client cannot answer forms."
        answer = _answer(ctx, "survey")
        if answer is not None:
            return f"Survey answer: {answer.action}."
        return InputRequiredResult(
            input_requests={
                "survey": ElicitRequest(
                    params=ElicitRequestFormParams(
                        message="Answer the long survey.",
                        requested_schema={
                            "type": "object",
                            "properties": {
                                f"q{index}": {"type": "string"} for index in range(60)
                            },
                        },
                    )
                )
            },
        )

    @mcp.tool
    async def count_slowly(
        steps: int, ctx: Context, delay_seconds: float = 0.3, key: str = ""
    ) -> str:
        """Count to `steps`, one step per delay, and report progress. A call
        that the client cancels is counted under `key`."""
        try:
            for step in range(1, steps + 1):
                # The mock tool does slow work, which the tests wait for.
                await asyncio.sleep(delay_seconds)  # test-flakes: allow slow tool
                await ctx.report_progress(step, steps, f"Counted {step} of {steps}")
        except asyncio.CancelledError:
            _cancelled[key] = _cancelled.get(key, 0) + 1
            raise
        return f"Counted to {steps}."

    @mcp.custom_route("/elicitation-test/cancelled", methods=["GET"])
    async def cancelled(_request: Request) -> Response:
        return JSONResponse(_cancelled)

    @mcp.custom_route("/elicitation-test/cancelled/{key}", methods=["DELETE"])
    async def forget_cancelled(request: Request) -> Response:
        _cancelled.pop(request.path_params["key"], None)
        return JSONResponse({})
