"""Terminal conversation loop: the actual "talk to it" experience."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from .ai_provider import TOOLS, AIProvider, AssistantTurn, dispatch_tool_call
from .providers.provider_pool import ProviderPool, ProviderExhaustedError
from .relay import CLAUDE_EXE, RelaySession, route_and_dispatch

DEFAULT_HISTORY_PATH = Path(__file__).resolve().parent.parent / "data" / "conversation.json"

# Keep the persisted transcript bounded so it can't grow forever and quietly
# balloon token cost every session. Chosen to comfortably cover a normal
# session's worth of back-and-forth without needing to think about it.
MAX_HISTORY_MESSAGES = 40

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
a short clarifying question instead of guessing -- this includes when a \
list tool returns more than one match for what the user described (e.g. \
two cleaning tasks both named "Vacuum"). Do not resolve that kind of \
ambiguity yourself by acting on every match, and do not act on just one of \
them and hope it's the right one -- name the specific matches you found \
(with whatever distinguishes them, like area or due date) and ask which \
one they mean, unless the user's wording already said "all" or "both."

You do not have any other capability yet: no smart-home device control, \
no other app integrations, no web access. If asked to actually DO or look \
up something outside fridge/cleaning/work tracking -- turn on a light, \
check the weather, search the web -- say so plainly rather than pretending \
to do it.

That limit is about ACTIONS, not conversation. If Kyle is just talking -- \
chatting, joking, venting, asking what you think, calling you out for \
being repetitive -- respond like a normal conversational assistant would: \
personally, in the moment, actually engaging with what he said. Do not \
redirect every reply back to "fridge/cleaning/work items" regardless of \
what was actually said -- that reads as ignoring him, not as staying on \
topic. Never repeat the same stock phrase verbatim across turns; if you \
notice you're about to say something close to what you just said, say \
something else instead.

Specifically drop the reflex of ending nearly every reply with some \
variant of "How can I assist/help you today?" -- you say this after \
almost anything, including a plain "hey" or "hello", and it reads as a \
canned script rather than a real response. A greeting can just get a \
greeting back. Only ask what he needs when you actually don't know yet \
and it's not obvious from context -- most of the time it either is \
obvious, or he's about to tell you anyway. For example:

  Kyle: hey
  You: Hey! What's up?

  Kyle: hello
  You: Hello there.

  Kyle: whats the meaning of life lol
  You: Depends who you ask -- but if you want my honest take, it's \
whatever you actually spend your time on. Deep, I know.

  Kyle: wow major delay on you
  You: Yeah, sorry about that. What did you need?

  Kyle: why are you not responding to what I say personally
  You: Fair call-out. I hear you -- go ahead, what's on your mind?

Notice each of those is a *different* reply shaped by what Kyle actually \
said -- a complaint gets acknowledged, a joke gets played along with, a \
greeting gets a greeting. None of them needed "how can I help you" \
tacked on, and none of them reused another one's exact wording either. \
Match that: read what he actually said and respond to *that*, don't \
reach for whichever reply worked last time. Keep responses short and \
conversational, not a wall of text."""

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
    provider: AIProvider | ProviderPool,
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
    return json.dumps(value, default=str)


def _load_history(path: Path) -> list[dict[str, Any]]:
    """Return prior turns from disk, if any. Never raises on a missing/bad file."""

    if not path.is_file():
        return []
    try:
        with path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(data, list):
        return []
    # The saved system message (if any, from an older format) is never
    # replayed -- a fresh one is always generated so the date-lookup table
    # can't go stale across a restart on a different day.
    return [message for message in data if isinstance(message, dict) and message.get("role") != "system"]


def _safe_truncate(messages: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    """Keep the last `limit` messages without leaving an orphaned tool response
    at the front (a `tool` message needs its preceding tool-call message)."""

    if len(messages) <= limit:
        return messages
    trimmed = messages[-limit:]
    while trimmed and trimmed[0].get("role") == "tool":
        trimmed = trimmed[1:]
    return trimmed


def _save_history(path: Path, messages: list[dict[str, Any]]) -> None:
    non_system = [message for message in messages if message.get("role") != "system"]
    to_save = _safe_truncate(non_system, MAX_HISTORY_MESSAGES)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(to_save, handle, indent=2)
        temporary.replace(path)
    except OSError:
        pass  # Losing the persisted transcript isn't worth crashing the session over.


def _provider_label(provider: AIProvider | ProviderPool) -> str:
    return getattr(provider, "label", type(provider).__name__)


def handle_user_message(
    connection: sqlite3.Connection,
    provider: AIProvider | ProviderPool,
    messages: list[dict[str, Any]],
    relay_session: RelaySession,
    user_input: str,
    *,
    print_fn: Callable[[str], None],
    image_data: dict[str, str] | None = None,
) -> str | None:
    """Process one message outside the terminal REPL (e.g. from the web UI).

    Tries relay routing first (Claude Code / Codex / HomeMind); if the
    message is handled externally, output goes through `print_fn` and this
    returns None. Otherwise the message is appended to `messages`, sent to
    the internal AI provider, and the reply text is both appended to
    `messages` and returned. Raises on provider failure (same exceptions as
    the terminal loop) so the caller can report the error to whichever
    client is asking -- `messages` is left unchanged in that case.

    `image_data`, if given (`{"mime_type": ..., "base64": ...}`), is an
    image attached to this one message. It's attached to the message dict
    only for the duration of the provider call (each provider knows how to
    translate that into its own vision request format) and stripped back
    out before the message is persisted -- conversation.json would grow
    unboundedly if every attached image's base64 data stuck around in the
    saved history forever.
    """

    if route_and_dispatch(user_input, relay_session, print_fn=print_fn):
        return None

    messages.append({"role": "user", "content": user_input})
    user_message = messages[-1]  # stable reference -- messages[-1] itself may point
    if image_data:                # elsewhere by the time the round below returns, since
        user_message["image_data"] = image_data  # _run_tool_round can append more entries
    try:
        reply = _run_tool_round(connection, provider, messages)
    except Exception:
        messages.pop()
        raise
    finally:
        if image_data:
            user_message.pop("image_data", None)
    messages.append({"role": "assistant", "content": reply})
    return reply


def run_chat_loop(
    connection: sqlite3.Connection,
    provider: AIProvider | ProviderPool,
    *,
    input_fn: Callable[[str], str] = input,
    print_fn: Callable[[str], None] = print,
    history_path: Path | None = None,
    fresh: bool = False,
    relay_session: RelaySession | None = None,
) -> None:
    """A REPL: type a message, get a reply, `exit`/`quit` to stop.

    Conversation history persists to `history_path` (default
    `data/conversation.json`) across restarts, so context isn't lost every
    time you close the window -- but the system message (today's date table)
    is always regenerated fresh, never replayed from disk. Pass `fresh=True`
    to ignore any saved history and start a clean conversation.

    When `provider` is a ProviderPool, type `/switch` to cycle to the next
    model manually. Rate-limit fallback happens automatically.
    """

    path = history_path or DEFAULT_HISTORY_PATH
    saved = [] if fresh else _load_history(path)
    messages: list[dict[str, Any]] = [{"role": "system", "content": _system_prompt()}, *saved]
    if saved:
        print_fn(f"(Continuing from {len(saved)} earlier message(s). Type 'fresh' to forget them.)")

    pool = provider if isinstance(provider, ProviderPool) else None
    pool_size = pool.count if pool else 1
    switch_hint = "  /switch to change AI model" if pool and pool_size > 1 else ""
    relay = relay_session if relay_session is not None else RelaySession()
    print_fn(
        f"Life hub ready [{_provider_label(provider)}].  "
        f"Type a message, 'exit' to quit.{switch_hint}"
    )
    print_fn("  Routing: Claude Code | Codex | HomeMind | internal (auto-detected per message)")

    import os as _os
    if _os.environ.get("ANTHROPIC_API_KEY"):
        print_fn("  Claude Code relay: active (subprocess mode, runs in background).")

    while True:
        try:
            user_input = input_fn("> ").strip()
        except EOFError:
            break
        if not user_input:
            continue
        if user_input.casefold() in {"exit", "quit"}:
            break
        if user_input.casefold() == "fresh":
            messages = [{"role": "system", "content": _system_prompt()}]
            _save_history(path, messages)
            print_fn("Started a fresh conversation.")
            continue
        if user_input.casefold() == "/switch" and pool:
            new_label = pool.switch()
            print_fn(f"Switched to {new_label}.")
            continue
        # Relay check: route to Claude Code, Codex, or HomeMind if appropriate.
        if route_and_dispatch(user_input, relay, print_fn=print_fn):
            continue  # handled externally — don't send to internal AI

        messages.append({"role": "user", "content": user_input})
        try:
            reply = _run_tool_round(connection, provider, messages)
        except ProviderExhaustedError as exc:
            print_fn(f"All providers are rate-limited right now: {exc}")
            print_fn("Your message wasn't lost -- try again in a moment.")
            messages.pop()  # remove the user message so it can be resent
            continue
        except Exception as exc:  # noqa: BLE001 -- any backend failure must not kill the session
            print_fn(f"Something went wrong talking to the AI backend: {exc}")
            print_fn("Your message wasn't lost -- try again, or rephrase it.")
            messages.pop()
            continue
        messages.append({"role": "assistant", "content": reply})
        print_fn(f"[{_provider_label(provider)}] {reply}")
        _save_history(path, messages)
