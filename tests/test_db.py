import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from lifeai import db


def _date(offset_days: int) -> str:
    return (datetime.now(timezone.utc).date() + timedelta(days=offset_days)).isoformat()


class LifeHubDatabaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "lifehub.db"
        self.connection = db.connect(self.path)
        db.initialize_database(self.connection)

    def tearDown(self) -> None:
        self.connection.close()
        self.temp.cleanup()

    def test_add_and_list_fridge_items(self) -> None:
        db.add_fridge_item(self.connection, name="Milk", quantity=1, unit="gallon", expires_on=_date(2))
        db.add_fridge_item(self.connection, name="Frozen peas", quantity=1, unit="bag", expires_on=_date(60))

        items = db.list_fridge_items(self.connection)
        self.assertEqual(2, len(items))
        # Sorted by soonest expiry first.
        self.assertEqual("Milk", items[0]["name"])

    def test_expiring_within_days_filters_correctly(self) -> None:
        db.add_fridge_item(self.connection, name="Milk", expires_on=_date(2))
        db.add_fridge_item(self.connection, name="Canned beans", expires_on=_date(365))

        soon = db.list_fridge_items(self.connection, expiring_within_days=3)
        self.assertEqual(["Milk"], [item["name"] for item in soon])

    def test_consume_fridge_item_excludes_it_by_default(self) -> None:
        item_id = db.add_fridge_item(self.connection, name="Yogurt")
        db.consume_fridge_item(self.connection, item_id)

        self.assertEqual([], db.list_fridge_items(self.connection))
        consumed = db.list_fridge_items(self.connection, include_consumed=True)
        self.assertEqual(1, len(consumed))
        self.assertIsNotNone(consumed[0]["consumed_at"])

    def test_consume_missing_item_raises(self) -> None:
        with self.assertRaises(db.LifeHubError):
            db.consume_fridge_item(self.connection, "not-a-real-id")

    def test_cleaning_task_due_today_by_default_and_overdue_filter(self) -> None:
        task_id = db.add_cleaning_task(self.connection, name="Vacuum", area="Living room", frequency_days=7)

        tasks = db.list_cleaning_tasks(self.connection)
        self.assertEqual(1, len(tasks))
        self.assertEqual(task_id, tasks[0]["id"])

        overdue = db.list_cleaning_tasks(self.connection, overdue_only=True)
        self.assertEqual(1, len(overdue))

    def test_mark_cleaning_done_pushes_next_due_date_forward(self) -> None:
        task_id = db.add_cleaning_task(self.connection, name="Mop kitchen", frequency_days=7)
        db.mark_cleaning_done(self.connection, task_id)

        tasks = db.list_cleaning_tasks(self.connection, overdue_only=True)
        self.assertEqual(0, len(tasks))

        all_tasks = db.list_cleaning_tasks(self.connection)
        self.assertEqual(_date(7), all_tasks[0]["next_due_at"])
        self.assertIsNotNone(all_tasks[0]["last_done_at"])

    def test_work_items_add_list_and_done(self) -> None:
        item_id = db.add_work_item(self.connection, title="Send invoice", due_at=_date(1))
        db.add_work_item(self.connection, title="Follow up call", due_at=_date(30))

        open_items = db.list_work_items(self.connection, status="open")
        self.assertEqual(2, len(open_items))

        db.mark_work_done(self.connection, item_id)
        self.assertEqual(1, len(db.list_work_items(self.connection, status="open")))
        self.assertEqual(1, len(db.list_work_items(self.connection, status="done")))

    def test_invalid_input_is_rejected(self) -> None:
        with self.assertRaises(db.LifeHubError):
            db.add_fridge_item(self.connection, name="   ")
        with self.assertRaises(db.LifeHubError):
            db.add_cleaning_task(self.connection, name="Dust", frequency_days=0)
        with self.assertRaises(db.LifeHubError):
            db.add_work_item(self.connection, title="")
        with self.assertRaises(db.LifeHubError):
            db.list_work_items(self.connection, status="not-a-status")

    def test_briefing_aggregates_all_three_domains(self) -> None:
        db.add_fridge_item(self.connection, name="Milk", expires_on=_date(1))
        db.add_fridge_item(self.connection, name="Canned beans", expires_on=_date(365))
        db.add_cleaning_task(self.connection, name="Vacuum", frequency_days=7)
        db.add_work_item(self.connection, title="Send invoice", due_at=_date(1))
        db.add_work_item(self.connection, title="Distant task", due_at=_date(30))

        briefing = db.build_briefing(self.connection, horizon_days=3)

        self.assertEqual(["Milk"], [item["name"] for item in briefing["expiring_soon"]])
        self.assertEqual(1, len(briefing["cleaning_overdue"]))
        self.assertEqual(["Send invoice"], [item["title"] for item in briefing["work_due_soon"]])


if __name__ == "__main__":
    unittest.main()
