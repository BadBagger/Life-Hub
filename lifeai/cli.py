"""Command-line interface for the local life hub."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import db

DEFAULT_DATABASE = Path(__file__).resolve().parent.parent / "data" / "lifehub.db"


def command_chat(args: argparse.Namespace) -> int:
    from .chat import run_chat_loop
    from .providers.openai_provider import OpenAIProvider, OpenAIProviderError

    try:
        provider = OpenAIProvider()
    except OpenAIProviderError as exc:
        print(f"Can't start chat: {exc}", file=sys.stderr)
        return 1
    connection = _connect(args)
    try:
        run_chat_loop(connection, provider)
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
        "chat", help="Talk to the life hub in plain English (requires OPENAI_API_KEY)."
    )
    chat.set_defaults(handler=command_chat)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.handler(args))


if __name__ == "__main__":
    sys.exit(main())
