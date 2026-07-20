"""Provider-agnostic conversation layer: tool schemas, dispatch, and the
interface every AI backend (OpenAI, Ollama, Claude, ...) implements.

Keeping this provider-agnostic means swapping the model behind the
conversation later doesn't require touching the chat loop or the tool
definitions -- only a new module implementing `AIProvider`.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from typing import Any, Protocol

from . import db

# --- Message / response shapes -----------------------------------------------
# Messages are plain dicts in OpenAI chat-completion shape
# ({"role": ..., "content": ..., ...}) since that shape is now a de facto
# standard several providers accept directly or can be adapted to cheaply.


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class AssistantTurn:
    content: str | None
    tool_calls: list[ToolCall] = field(default_factory=list)


class AIProvider(Protocol):
    def get_completion(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> AssistantTurn: ...


# --- Tool schemas (OpenAI function-calling format) ---------------------------

TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "add_fridge_item",
            "description": "Add an item to the fridge/pantry tracker.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "quantity": {"type": "number", "description": "Defaults to 1 if not given."},
                    "unit": {"type": "string", "description": "e.g. gallon, bag, box. Optional."},
                    "expires_on": {"type": "string", "description": "ISO date YYYY-MM-DD, only if known."},
                    "notes": {"type": "string"},
                },
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_fridge_items",
            "description": "List fridge/pantry items, optionally filtered to items expiring soon.",
            "parameters": {
                "type": "object",
                "properties": {
                    "expiring_within_days": {"type": "integer"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "consume_fridge_item",
            "description": "Mark a fridge/pantry item as used up. Requires the exact item ID from a prior list.",
            "parameters": {
                "type": "object",
                "properties": {"item_id": {"type": "string"}},
                "required": ["item_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_cleaning_task",
            "description": "Add a recurring cleaning task.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "area": {"type": "string"},
                    "frequency_days": {"type": "integer", "description": "How often this repeats, in days."},
                    "notes": {"type": "string"},
                },
                "required": ["name", "frequency_days"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_cleaning_tasks",
            "description": "List cleaning tasks, optionally only ones that are currently overdue.",
            "parameters": {
                "type": "object",
                "properties": {"overdue_only": {"type": "boolean"}},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "mark_cleaning_done",
            "description": "Mark a cleaning task as done today; schedules its next occurrence automatically.",
            "parameters": {
                "type": "object",
                "properties": {"task_id": {"type": "string"}},
                "required": ["task_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_work_item",
            "description": "Add a work/task item.",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "due_at": {"type": "string", "description": "ISO date YYYY-MM-DD, only if known."},
                    "notes": {"type": "string"},
                },
                "required": ["title"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_work_items",
            "description": "List work items, optionally filtered by status.",
            "parameters": {
                "type": "object",
                "properties": {"status": {"type": "string", "enum": ["open", "done"]}},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "mark_work_done",
            "description": "Mark a work item as done.",
            "parameters": {
                "type": "object",
                "properties": {"item_id": {"type": "string"}},
                "required": ["item_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_briefing",
            "description": (
                "Get a summary of what needs attention soon: food expiring, "
                "overdue cleaning, and work due soon."
            ),
            "parameters": {
                "type": "object",
                "properties": {"horizon_days": {"type": "integer"}},
            },
        },
    },
]


def dispatch_tool_call(connection: sqlite3.Connection, name: str, arguments: dict[str, Any]) -> Any:
    """Execute one tool call against the local database.

    Never raises for expected input errors (LifeHubError) -- returns an
    {"error": ...} dict instead so the model can react in conversation
    rather than the chat loop crashing. Unknown tool names are likewise
    reported as an error, not an exception.
    """

    try:
        if name == "add_fridge_item":
            item_id = db.add_fridge_item(
                connection,
                name=arguments["name"],
                quantity=arguments.get("quantity", 1),
                unit=arguments.get("unit", ""),
                expires_on=arguments.get("expires_on"),
                notes=arguments.get("notes", ""),
            )
            return {"item_id": item_id}
        if name == "list_fridge_items":
            return db.list_fridge_items(
                connection, expiring_within_days=arguments.get("expiring_within_days")
            )
        if name == "consume_fridge_item":
            db.consume_fridge_item(connection, arguments["item_id"])
            return {"status": "consumed"}
        if name == "add_cleaning_task":
            task_id = db.add_cleaning_task(
                connection,
                name=arguments["name"],
                area=arguments.get("area", ""),
                frequency_days=arguments["frequency_days"],
                notes=arguments.get("notes", ""),
            )
            return {"task_id": task_id}
        if name == "list_cleaning_tasks":
            return db.list_cleaning_tasks(connection, overdue_only=arguments.get("overdue_only", False))
        if name == "mark_cleaning_done":
            db.mark_cleaning_done(connection, arguments["task_id"])
            return {"status": "done"}
        if name == "add_work_item":
            item_id = db.add_work_item(
                connection,
                title=arguments["title"],
                due_at=arguments.get("due_at"),
                notes=arguments.get("notes", ""),
            )
            return {"item_id": item_id}
        if name == "list_work_items":
            return db.list_work_items(connection, status=arguments.get("status"))
        if name == "mark_work_done":
            db.mark_work_done(connection, arguments["item_id"])
            return {"status": "done"}
        if name == "get_briefing":
            return db.build_briefing(connection, horizon_days=arguments.get("horizon_days", 3))
        return {"error": f"unknown tool: {name}"}
    except db.LifeHubError as exc:
        return {"error": str(exc)}
    except KeyError as exc:
        return {"error": f"missing required argument: {exc}"}
