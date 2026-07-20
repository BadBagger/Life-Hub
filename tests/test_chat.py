import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from lifeai import db
from lifeai.ai_provider import AssistantTurn, ToolCall, dispatch_tool_call
from lifeai.chat import _system_prompt, run_chat_loop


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

    def test_system_prompt_grounds_the_model_in_the_real_current_date(self) -> None:
        provider = StubProvider([AssistantTurn(content="Hi there!")])
        inputs = iter(["hello", "exit"])
        run_chat_loop(
            self.connection,
            provider,
            input_fn=lambda _prompt: next(inputs),
            print_fn=lambda _text: None,
        )
        system_message = provider.seen_messages[0][0]
        self.assertEqual("system", system_message["role"])
        today = datetime.now(timezone.utc).date().isoformat()
        self.assertIn(today, system_message["content"])
        self.assertIn("no other source of the current date", system_message["content"])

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


class SystemPromptTests(unittest.TestCase):
    def test_injected_date_matches_the_given_moment_exactly(self) -> None:
        # A fixed, known Monday so the weekday name is deterministic too.
        fixed_moment = datetime(2026, 7, 20, 12, 0, tzinfo=timezone.utc)
        prompt = _system_prompt(now=fixed_moment)
        self.assertIn("2026-07-20", prompt)
        self.assertIn("Monday", prompt)

    def test_date_lookup_table_gives_correct_weekday_for_each_real_calendar_date(self) -> None:
        # This is the actual bug that shipped: gpt-4o-mini, told only "today
        # is 2026-07-20 (Monday)", computed "this Friday" as 2026-07-22 --
        # a Wednesday. The table must let it look up rather than calculate.
        fixed_moment = datetime(2026, 7, 20, 12, 0, tzinfo=timezone.utc)
        prompt = _system_prompt(now=fixed_moment)
        self.assertIn("2026-07-20 Monday (today)", prompt)
        self.assertIn("2026-07-21 Tuesday (tomorrow)", prompt)
        self.assertIn("2026-07-24 Friday", prompt)
        self.assertNotIn("2026-07-22 Friday", prompt)  # the actual wrong answer the model gave


if __name__ == "__main__":
    unittest.main()
