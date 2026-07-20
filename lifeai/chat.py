"""Terminal conversation loop: the actual "talk to it" experience."""

from __future__ import annotations

import sqlite3
from typing import Any, Callable

from .ai_provider import TOOLS, AIProvider, dispatch_tool_call

SYSTEM_PROMPT = """You are Kyle's personal life-hub assistant: a friendly, \
concise home assistant, similar in spirit to Siri or Gemini, but scoped to \
one job today -- tracking fridge/pantry items, recurring cleaning tasks, \
and work items, and helping Kyle stay on top of all three in one place.

You can read and modify this data using the tools you're given. When you \
take an action (adding, completing, or consuming something), briefly \
confirm exactly what you did in plain language. When a request is \
ambiguous (e.g. which item/task they mean), ask a short clarifying \
question instead of guessing.

You do not have any other capability yet: no smart-home device control, \
no other app integrations, no web access. If asked for something outside \
fridge/cleaning/work tracking, say so plainly rather than pretending to \
do it. Keep responses short and conversational, not a wall of text."""

MAX_TOOL_ROUNDS = 6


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

    messages: list[dict[str, Any]] = [{"role": "system", "content": SYSTEM_PROMPT}]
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
