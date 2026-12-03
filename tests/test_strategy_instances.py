"""Read-only discovery, ordering, and short instance identity tests."""
from contextlib import redirect_stdout
from datetime import datetime, timezone
from hashlib import sha256
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tradeplans.cli.main import main
from tradeplans.execution.state import EventKind, StrategyEvent
from tradeplans.store import database
from tradeplans.store.instances import list_instances, resolve_instance_id
from tradeplans.store.journal import SQLiteJournal
from tests.test_strategy_run_cli import PLAN


class InstanceTests(unittest.TestCase):
    def test_unfinished_first_and_unique_prefixes(self):
        with TemporaryDirectory() as root:
            db = Path(root) / "state.sqlite3"
            plan = Path(root) / "plan.yaml"
            plan.write_text(PLAN, encoding="utf-8")
            digest = sha256(plan.read_bytes()).hexdigest()
            with patch.object(database, "legacy_db_path", return_value=db.with_suffix(".legacy")):
                for instance, complete, day in (("abcdefgh-old", False, 1),
                                                 ("abcdefgh-new", False, 2),
                                                 ("complete-id", True, 3)):
                    with SQLiteJournal(instance, digest, "account", path=db) as journal:
                        journal.activate("enter", plan_id="diagnostic", terminal_steps=("done",))
                        if complete:
                            journal.append(StrategyEvent(kind=EventKind.STEP_ADVANCED,
                                instance_id=instance, definition_hash=digest, step_key="enter",
                                data={"destination": "done"}))
                        else:
                            journal.append(StrategyEvent(kind=EventKind.RUN_SUSPENDED,
                                instance_id=instance, definition_hash=digest, step_key="enter",
                                occurred_at=datetime(2026, 12, day, tzinfo=timezone.utc)))
            rows = list_instances(path=db, plan_path=plan)
            self.assertEqual([row.instance_id for row in rows],
                             ["abcdefgh-new", "abcdefgh-old", "complete-id"])
            self.assertEqual([row.status for row in rows], ["Suspended", "Suspended", "Completed"])
            self.assertEqual(list_instances(path=db)[-1].status, "Completed")
            with self.assertRaisesRegex(ValueError, "Ambiguous"):
                resolve_instance_id("abcdefgh", path=db)
            self.assertEqual(resolve_instance_id(rows[0].short_id, path=db), "abcdefgh-new")
            with (patch.object(database, "default_db_path", return_value=db),
                  patch("tradeplans.conf.ensure_config_file") as config,
                  redirect_stdout(StringIO()) as out):
                self.assertEqual(main(["strategy", "run", "--list", "--plan", str(plan)]), 0)
            config.assert_not_called()
            self.assertIn("Completed", out.getvalue())

    def test_missing_database_is_not_created(self):
        with TemporaryDirectory() as root:
            path = Path(root) / "missing.sqlite3"
            self.assertEqual(list_instances(path=path), [])
            self.assertFalse(path.exists())
