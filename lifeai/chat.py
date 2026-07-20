"""Terminal conversation loop: the actual "talk to it" experience."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from .ai_provider import TOOLS, AIProvider, dispatch_tool_call

# Models are unreliable at calendar arithmetic even when told "today" --
# verified live: given "today is 2026-07-20 (Monday)", gpt-4o-mini computed
# "this Friday" as 2026-07-22, which is a Wednesday. Spelling out the next
# two weeks as an explicit lookup table (something models are good at
# matching against) instead of leaving it to compute (something models are
# bad at) fixed it in a follow-up live check.
DATE_LOOKUP_DAYS = 14

SYSTEM_PROMPT_TEMPLATE = """You are Kyle's personal life-hub assistant: a friendly, \
concise home assistant, similar in spirit to Siri or Gemini, but scoped to \
one job today -- tracking fridge/pantry items, recurring cleaning tasks, \
and work items, and helping Kyle stay on top of all three in one place.

Today's date is {today} ({weekday}). You have no other source of the \
current date or time. Do not calculate weekdays yourself -- look them up \
in this exact table instead, since calendar arithmetic is easy to get \
wrong:

{date_table}

Use this table for anything like "this Friday", "next Tuesday", "in 3 \
days" -- find the matching row, don't compute it. Pass dates to tools as \
exact ISO YYYY-MM-DD values. If a request needs a date further out than \
this table covers, say so instead of guessing.

You can read and modify this data using the tools you're given, and they \
are your ONLY source of truth about what's actually stored -- earlier \
messages in this conversation are not reliable evidence of real state, \
including your own earlier replies. Never say "I already added that" or \
"nothing is due" based on something said earlier in the chat; always call \
the matching tool first (list/add/consume/done) and answer from its \
result. If asked to add something, call the add tool every time you're \
asked, even if a similar request happened earlier in this conversation -- \
duplicate entries are harmless and easy to fix, but a skipped action that \
you only pretended to do is not.

When you take an action, briefly confirm exactly what you did in plain \
language, including the exact date you used, so a wrong guess is easy to \
catch. When a request is ambiguous (e.g. which item/task they mean), ask \
a short clarifying question instead of guessing.

You do not have any other capability yet: no smart-home device control, \
no other app integrations, no web access. If asked for something outside \
fridge/cleaning/work tracking, say so plainly rather than pretending to \
do it. Keep responses short and conversational, not a wall of text."""

MAX_TOOL_ROUNDS = 6


def _date_lookup_table(today: datetime, *, days: int = DATE_LOOKUP_DAYS) -> str:
    rows = []
    for offset in range(days + 1):
        moment = today + timedelta(days=offset)
        label = {0: " (today)", 1: " (tomorrow)"}.get(offset, "")
        rows.append(f"{moment.date().isoformat()} {moment.strftime('%A')}{label}")
    return "\n".join(rows)


def _system_prompt(*, now: datetime | None = None) -> str:
    moment = now or datetime.now(timezone.utc)
    return SYSTEM_PROMPT_TEMPLATE.format(
        today=moment.date().isoformat(),
        weekday=moment.strftime("%A"),
        date_table=_date_lookup_table(moment),
    )


def _run_tool_round(
    connection: sqlite3.Connection,
    provider: AIProvider,
    messages: list[dict[str, Any]],
) -> str:
    """Call the provider, executing any tool calls, until it produces a plain reply."""

    for _ in range(MAX_TOOL_ROUNDS):
        turn = provider.get_completion(messages, TOOLS)
        if not turn.tool_calls:
            return turn.content or ""
        messages.append(
            {
                "role": "assistant",
                "content": turn.content,
                "tool_calls": [
                    {
                        "id": call.id,
                        "type": "function",
                        "function": {"name": call.name, "arguments": _dumps(call.arguments)},
                    }
                    for call in turn.tool_calls
                ],
            }
        )
        for call in turn.tool_calls:
            result = dispatch_tool_call(connection, call.name, call.arguments)
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call.id,
                    "name": call.name,
                    "content": _dumps(result),
                }
            )
    return "Sorry, that took too many steps -- try rephrasing or breaking it into smaller requests."


def _dumps(value: Any) -> str:
    import json

    return json.dumps(value, default=str)


def run_chat_loop(
    connection: sqlite3.Connection,
    provider: AIProvider,
    *,
    input_fn: Callable[[str], str] = input,
    print_fn: Callable[[str], None] = print,
) -> None:
    """A REPL: type a message, get a reply, `exit`/`quit` to stop."""

    messages: list[dict[str, Any]] = [{"role": "system", "content": _system_prompt()}]
    print_fn("Life hub ready. Type a message, or 'exit' to quit.")
    while True:
        try:
            user_input = input_fn("> ").strip()
        except EOFError:
            break
        if not user_input:
            continue
        if user_input.casefold() in {"exit", "quit"}:
            break
        messages.append({"role": "user", "content": user_input})
        reply = _run_tool_round(connection, provider, messages)
        messages.append({"role": "assistant", "content": reply})
        print_fn(reply)
