"""Command-line interface for the local life hub."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import db

DEFAULT_DATABASE = Path(__file__).resolve().parent.parent / "data" / "lifehub.db"


def _build_provider_pool(only: str | None = None):
    """Build an ordered ProviderPool from whichever providers are available.

    Order: local Ollama (free, private, no API cost) → Claude → GPT-4o →
    GPT-4o-mini (cheapest cloud fallback). Local goes first so everyday
    fridge/cleaning/work chat doesn't spend API credits on requests a local
    model handles fine; it also participates in the pool's normal
    rate-limit/failure fallback, so if Ollama isn't running or drops mid
    conversation, the next provider in line picks it up automatically.
    Pass `only` to force a single provider by name ("ollama", "claude", or
    "openai"). Returns a ProviderPool (even with one entry) so the chat loop
    always gets the same interface regardless of how many providers are
    available.
    """
    import os
    from .providers.provider_pool import ProviderPool
    from .providers.ollama_provider import OllamaProvider, OllamaProviderError
    from .providers.claude_provider import ClaudeProvider, ClaudeProviderError
    from .providers.openai_provider import OpenAIProvider, OpenAIProviderError

    pairs = []
    errors = []

    want_ollama = only in (None, "ollama")
    want_claude = only in (None, "claude")
    want_openai = only in (None, "openai")

    if want_ollama:
        try:
            p = OllamaProvider()
            pairs.append((f"local:{p.model}", p))
        except OllamaProviderError as exc:
            errors.append(f"Local (Ollama): {exc}")

    if want_claude:
        try:
            p = ClaudeProvider()
            pairs.append((p.model, p))
        except ClaudeProviderError as exc:
            errors.append(f"Claude: {exc}")

    if want_openai:
        # Prefer the model in OPENAI_MODEL if set; otherwise try gpt-4o then mini.
        custom = os.environ.get("OPENAI_MODEL")
        models = [custom] if custom else ["gpt-4o", "gpt-4o-mini"]
        for model in models:
            try:
                p = OpenAIProvider(model=model)
                pairs.append((model, p))
                break
            except OpenAIProviderError as exc:
                errors.append(f"OpenAI ({model}): {exc}")

    if not pairs:
        msg = "No AI providers are available. Either:\n"
        msg += "  - Run Ollama locally with `ollama pull qwen3:14b`, or\n"
        msg += "  - Set an API key: ANTHROPIC_API_KEY (Claude) or OPENAI_API_KEY (OpenAI)\n"
        if errors:
            msg += "\nErrors encountered:\n" + "\n".join(f"  {e}" for e in errors)
        raise RuntimeError(msg)

    if errors:
        print(f"Note: some providers skipped — {'; '.join(errors)}", file=sys.stderr)

    return ProviderPool(pairs)


def command_chat(args: argparse.Namespace) -> int:
    from .chat import run_chat_loop

    try:
        pool = _build_provider_pool(only=getattr(args, "provider", None))
    except RuntimeError as exc:
        print(f"Can't start chat: {exc}", file=sys.stderr)
        return 1
    connection = _connect(args)
    try:
        run_chat_loop(connection, pool, fresh=args.fresh)
    finally:
        connection.close()
    return 0


def _print(payload: Any) -> None:
    print(json.dumps(payload, indent=2, default=str))


def _connect(args: argparse.Namespace) -> Any:
    return db.connect(args.database)


def command_init(args: argparse.Namespace) -> int:
    connection = _connect(args)
    try:
        db.initialize_database(connection)
    finally:
        connection.close()
    _print({"database": str(args.database), "status": "initialized"})
    return 0


def command_fridge_add(args: argparse.Namespace) -> int:
    connection = _connect(args)
    try:
        item_id = db.add_fridge_item(
            connection,
            name=args.name,
            quantity=args.quantity,
            unit=args.unit or "",
            expires_on=args.expires,
            notes=args.notes or "",
        )
    finally:
        connection.close()
    _print({"item_id": item_id})
    return 0


def command_fridge_list(args: argparse.Namespace) -> int:
    connection = _connect(args)
    try:
        items = db.list_fridge_items(
            connection,
            expiring_within_days=args.expiring_within_days,
            include_consumed=args.include_consumed,
        )
    finally:
        connection.close()
    _print({"count": len(items), "items": items})
    return 0


def command_fridge_consume(args: argparse.Namespace) -> int:
    connection = _connect(args)
    try:
        db.consume_fridge_item(connection, args.item_id)
    finally:
        connection.close()
    _print({"item_id": args.item_id, "status": "consumed"})
    return 0


def command_clean_add(args: argparse.Namespace) -> int:
    connection = _connect(args)
    try:
        task_id = db.add_cleaning_task(
            connection,
            name=args.name,
            area=args.area or "",
            frequency_days=args.frequency_days,
            notes=args.notes or "",
        )
    finally:
        connection.close()
    _print({"task_id": task_id})
    return 0


def command_clean_list(args: argparse.Namespace) -> int:
    connection = _connect(args)
    try:
        tasks = db.list_cleaning_tasks(connection, overdue_only=args.overdue)
    finally:
        connection.close()
    _print({"count": len(tasks), "tasks": tasks})
    return 0


def command_clean_done(args: argparse.Namespace) -> int:
    connection = _connect(args)
    try:
        db.mark_cleaning_done(connection, args.task_id)
    finally:
        connection.close()
    _print({"task_id": args.task_id, "status": "done"})
    return 0


def command_work_add(args: argparse.Namespace) -> int:
    connection = _connect(args)
    try:
        item_id = db.add_work_item(
            connection,
            title=args.title,
            due_at=args.due,
            notes=args.notes or "",
        )
    finally:
        connection.close()
    _print({"item_id": item_id})
    return 0


def command_work_list(args: argparse.Namespace) -> int:
    connection = _connect(args)
    try:
        items = db.list_work_items(connection, status=args.status)
    finally:
        connection.close()
    _print({"count": len(items), "items": items})
    return 0


def command_work_done(args: argparse.Namespace) -> int:
    connection = _connect(args)
    try:
        db.mark_work_done(connection, args.item_id)
    finally:
        connection.close()
    _print({"item_id": args.item_id, "status": "done"})
    return 0


def command_web(args: argparse.Namespace) -> int:
    from .web.server import run

    run(host=args.host, port=args.port, database=args.database, auth_path=args.auth_path)
    return 0


def command_desktop(args: argparse.Namespace) -> int:
    from .desktop import main as desktop_main

    return desktop_main(database=args.database, port=args.port)


def command_briefing(args: argparse.Namespace) -> int:
    connection = _connect(args)
    try:
        briefing = db.build_briefing(connection, horizon_days=args.horizon_days)
    finally:
        connection.close()
    _print(briefing)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="lifeai")
    parser.add_argument("--database", type=Path, default=DEFAULT_DATABASE)
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("init", help="Create the local database.").set_defaults(handler=command_init)

    fridge = subparsers.add_parser("fridge", help="Track fridge/pantry items.")
    fridge_sub = fridge.add_subparsers(dest="fridge_command", required=True)
    fridge_add = fridge_sub.add_parser("add")
    fridge_add.add_argument("--name", required=True)
    fridge_add.add_argument("--quantity", type=float, default=1)
    fridge_add.add_argument("--unit", default="")
    fridge_add.add_argument("--expires", help="ISO date, e.g. 2026-07-25")
    fridge_add.add_argument("--notes", default="")
    fridge_add.set_defaults(handler=command_fridge_add)
    fridge_list = fridge_sub.add_parser("list")
    fridge_list.add_argument("--expiring-within-days", type=int)
    fridge_list.add_argument("--include-consumed", action="store_true")
    fridge_list.set_defaults(handler=command_fridge_list)
    fridge_consume = fridge_sub.add_parser("consume")
    fridge_consume.add_argument("item_id")
    fridge_consume.set_defaults(handler=command_fridge_consume)

    clean = subparsers.add_parser("clean", help="Track recurring cleaning tasks.")
    clean_sub = clean.add_subparsers(dest="clean_command", required=True)
    clean_add = clean_sub.add_parser("add")
    clean_add.add_argument("--name", required=True)
    clean_add.add_argument("--area", default="")
    clean_add.add_argument("--frequency-days", type=int, required=True)
    clean_add.add_argument("--notes", default="")
    clean_add.set_defaults(handler=command_clean_add)
    clean_list = clean_sub.add_parser("list")
    clean_list.add_argument("--overdue", action="store_true")
    clean_list.set_defaults(handler=command_clean_list)
    clean_done = clean_sub.add_parser("done")
    clean_done.add_argument("task_id")
    clean_done.set_defaults(handler=command_clean_done)

    work = subparsers.add_parser("work", help="Track work/workday items.")
    work_sub = work.add_subparsers(dest="work_command", required=True)
    work_add = work_sub.add_parser("add")
    work_add.add_argument("--title", required=True)
    work_add.add_argument("--due", help="ISO date, e.g. 2026-07-22")
    work_add.add_argument("--notes", default="")
    work_add.set_defaults(handler=command_work_add)
    work_list = work_sub.add_parser("list")
    work_list.add_argument("--status", choices=("open", "done"))
    work_list.set_defaults(handler=command_work_list)
    work_done = work_sub.add_parser("done")
    work_done.add_argument("item_id")
    work_done.set_defaults(handler=command_work_done)

    briefing = subparsers.add_parser("briefing", help="Summarize what needs attention soon.")
    briefing.add_argument("--horizon-days", type=int, default=3)
    briefing.set_defaults(handler=command_briefing)

    chat = subparsers.add_parser(
        "chat",
        help="Talk to the life hub in plain English. Uses Claude and/or OpenAI based on available API keys.",
    )
    chat.add_argument(
        "--fresh", action="store_true", help="Ignore any saved conversation and start clean."
    )
    chat.add_argument(
        "--provider",
        choices=("ollama", "claude", "openai"),
        default=None,
        help="Force a specific provider instead of auto-detecting from available keys.",
    )
    chat.set_defaults(handler=command_chat)

    web = subparsers.add_parser(
        "web", help="Run the Life Hub web UI as a local server (open in a browser)."
    )
    web.add_argument("--host", default="127.0.0.1")
    web.add_argument("--port", type=int, default=8791)
    web.add_argument(
        "--auth-path",
        type=Path,
        default=None,
        help=(
            "Where to store the PIN/session secret (default: data/auth.json, "
            "shared with `lifeai desktop`). Point this at a throwaway path for "
            "test/dev instances so they don't regenerate the PIN a real "
            "already-running instance is relying on."
        ),
    )
    web.set_defaults(handler=command_web)

    desktop = subparsers.add_parser(
        "desktop", help="Open Life Hub as a native desktop window (recommended)."
    )
    desktop.add_argument("--port", type=int, default=8791)
    desktop.set_defaults(handler=command_desktop)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.handler(args))


if __name__ == "__main__":
    sys.exit(main())
