import tempfile
import unittest
from pathlib import Path

from lifeai import db
from lifeai.ai_provider import AssistantTurn, ToolCall, dispatch_tool_call
from lifeai.chat import run_chat_loop


class StubProvider:
    """A scripted AIProvider: returns each queued turn in order. No network calls."""

    def __init__(self, turns: list[AssistantTurn]) -> None:
        self._turns = list(turns)
        self.seen_messages: list[list[dict]] = []

    def get_completion(self, messages, tools):
        self.seen_messages.append([dict(message) for message in messages])
        return self._turns.pop(0)


class DispatchToolCallTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.connection = db.connect(Path(self.temp.name) / "lifehub.db")
        db.initialize_database(self.connection)

    def tearDown(self) -> None:
        self.connection.close()
        self.temp.cleanup()

    def test_add_and_list_fridge_item_round_trips(self) -> None:
        added = dispatch_tool_call(self.connection, "add_fridge_item", {"name": "Milk"})
        self.assertIn("item_id", added)
        items = dispatch_tool_call(self.connection, "list_fridge_items", {})
        self.assertEqual(["Milk"], [item["name"] for item in items])

    def test_unknown_tool_returns_error_dict_not_exception(self) -> None:
        result = dispatch_tool_call(self.connection, "delete_universe", {})
        self.assertIn("error", result)

    def test_missing_required_argument_returns_error_dict(self) -> None:
        result = dispatch_tool_call(self.connection, "add_fridge_item", {})
        self.assertIn("error", result)

    def test_domain_error_is_caught_and_returned_as_error_dict(self) -> None:
        result = dispatch_tool_call(self.connection, "consume_fridge_item", {"item_id": "nope"})
        self.assertIn("error", result)

    def test_get_briefing_tool_matches_db_function(self) -> None:
        dispatch_tool_call(self.connection, "add_work_item", {"title": "Send invoice"})
        briefing = dispatch_tool_call(self.connection, "get_briefing", {})
        self.assertIn("expiring_soon", briefing)
        self.assertIn("cleaning_overdue", briefing)
        self.assertIn("work_due_soon", briefing)


class ChatLoopTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.connection = db.connect(Path(self.temp.name) / "lifehub.db")
        db.initialize_database(self.connection)

    def tearDown(self) -> None:
        self.connection.close()
        self.temp.cleanup()

    def test_plain_reply_with_no_tool_calls(self) -> None:
        provider = StubProvider([AssistantTurn(content="Hi there!")])
        inputs = iter(["hello", "exit"])
        outputs: list[str] = []
        run_chat_loop(
            self.connection,
            provider,
            input_fn=lambda _prompt: next(inputs),
            print_fn=outputs.append,
        )
        self.assertIn("Hi there!", outputs)

    def test_tool_call_executes_against_real_db_then_final_reply(self) -> None:
        provider = StubProvider(
            [
                AssistantTurn(
                    content=None,
                    tool_calls=[ToolCall(id="call-1", name="add_fridge_item", arguments={"name": "Eggs"})],
                ),
                AssistantTurn(content="Added eggs to the fridge."),
            ]
        )
        inputs = iter(["add eggs to the fridge", "exit"])
        outputs: list[str] = []
        run_chat_loop(
            self.connection,
            provider,
            input_fn=lambda _prompt: next(inputs),
            print_fn=outputs.append,
        )
        self.assertIn("Added eggs to the fridge.", outputs)
        items = db.list_fridge_items(self.connection)
        self.assertEqual(["Eggs"], [item["name"] for item in items])

    def test_exit_command_stops_the_loop_without_calling_provider(self) -> None:
        provider = StubProvider([])
        run_chat_loop(
            self.connection,
            provider,
            input_fn=lambda _prompt: "exit",
            print_fn=lambda _text: None,
        )
        self.assertEqual([], provider.seen_messages)

    def test_runaway_tool_calls_stop_after_max_rounds(self) -> None:
        loop_turn = AssistantTurn(
            content=None,
            tool_calls=[ToolCall(id="call-x", name="list_fridge_items", arguments={})],
        )
        provider = StubProvider([loop_turn] * 6)
        inputs = iter(["keep going forever", "exit"])
        outputs: list[str] = []
        run_chat_loop(
            self.connection,
            provider,
            input_fn=lambda _prompt: next(inputs),
            print_fn=outputs.append,
        )
        self.assertTrue(any("too many steps" in text for text in outputs))


if __name__ == "__main__":
    unittest.main()
