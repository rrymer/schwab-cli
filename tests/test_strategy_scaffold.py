"""Offline strategy scaffold tests."""
from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tradeplans.cli.dispatcher import main
from tradeplans.strategy import get_loader
from tradeplans.monitoring.strategy import observe_step


class ScaffoldTests(unittest.TestCase):
    def test_creates_valid_strategy_without_runtime_initialization(self):
        with TemporaryDirectory() as root:
            path = Path(root) / "my strategy.yaml"
            with (patch("tradeplans.conf.ensure_config_file") as config,
                  patch("tradeplans.store.database.initialize") as database,
                  patch("tradeplans.brokers.schwab.auth.get_access_token") as auth,
                  redirect_stdout(StringIO())):
                self.assertEqual(main(["strategy", "init", str(path)]), 0)
            config.assert_not_called()
            database.assert_not_called()
            auth.assert_not_called()
            plan = get_loader(path).load()
            self.assertEqual(plan.id, "my strategy")
            self.assertEqual(list(plan.steps), ["enter", "manage", "done"])
            self.assertTrue(plan.validate_rules().valid)
            context = {"positions.shares.is_flat": True, "market.ask": 499}
            self.assertTrue(observe_step(plan, context).triggered)
            context = {"positions.shares.quantity": 1, "market.bid": 489,
                       "positions.shares.is_flat": False, "market.close": 489}
            self.assertEqual(observe_step(plan, context, step_name="manage").next_step, "done")

    def test_existing_file_is_not_overwritten(self):
        with TemporaryDirectory() as root:
            path = Path(root) / "existing.yml"
            path.write_text("keep me", encoding="utf-8")
            with redirect_stderr(StringIO()):
                self.assertEqual(main(["strategy", "init", str(path)]), 1)
            self.assertEqual(path.read_text(encoding="utf-8"), "keep me")

    def test_invalid_extension(self):
        with TemporaryDirectory() as root:
            path = Path(root) / "invalid.txt"
            with redirect_stderr(StringIO()):
                self.assertEqual(main(["strategy", "init", str(path)]), 1)
            self.assertFalse(path.exists())
