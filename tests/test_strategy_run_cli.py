"""Diagnostic strategy CLI tests, with no broker or database access."""
from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tradeplans.cli.main import main

PLAN = """strategy:
  id: diagnostic
  name: diagnostic
  version: 1
  positions:
    shares: {type: EQUITY, symbol: SPY}
  entry: enter
  steps:
    enter:
      destination: done
      rules:
        - repeat: ONCE
          when: {op: "*"}
          actions:
            - {action: LOG, message: "hello"}
            - {action: ADVANCE}
    done:
      rules: []
"""


class StrategyRunTests(unittest.TestCase):
    def test_diagnostic_local_control_flow(self):
        with TemporaryDirectory() as root:
            path = Path(root) / "plan.yaml"
            path.write_text(PLAN, encoding="utf-8")
            with (patch("tradeplans.conf.ensure_config_file"),
                  patch("tradeplans.execution.runner.schwab_snapshot", return_value={}) as snapshot,
                  redirect_stdout(StringIO()) as out):
                self.assertEqual(main(["strategy", "run", str(path), "--once"]), 0)
            snapshot.assert_called_once()
            self.assertIn('"message": "hello"', out.getvalue())
            self.assertIn('"step": "done"', out.getvalue())
            self.assertIn('"kind":"RULE_INVOKED"', out.getvalue())
            self.assertIn('"kind":"RULE_COMPLETED"', out.getvalue())

    def test_trade_stops_without_submission(self):
        with TemporaryDirectory() as root:
            path = Path(root) / "plan.yaml"
            path.write_text(PLAN.replace('{action: LOG, message: "hello"}',
                                         '{action: BUY, target: shares, sizing: 1}'), encoding="utf-8")
            with (patch("tradeplans.conf.ensure_config_file"),
                  patch("tradeplans.execution.runner.schwab_snapshot", return_value={}),
                  patch("tradeplans.brokers.schwab.orders.submit_order") as submit,
                  patch("tradeplans.store.database.connect") as connect,
                  redirect_stdout(StringIO()), redirect_stderr(StringIO()) as errors):
                self.assertEqual(main(["strategy", "run", str(path), "--once"]), 1)
            submit.assert_not_called()
            connect.assert_not_called()
            self.assertIn("no order submitted", errors.getvalue())

    def test_missing_submit_plan_rejected_before_setup(self):
        with (patch("tradeplans.conf.ensure_config_file") as config,
              patch("tradeplans.cli.dispatcher.build_task") as build,
              redirect_stderr(StringIO())):
            self.assertEqual(main(["strategy", "run", "missing.yaml", "--submit"]), 1)
        config.assert_not_called()
        build.assert_not_called()

    def test_submit_routes_to_durable_mode(self):
        with TemporaryDirectory() as root:
            path = Path(root) / "plan.yaml"
            path.write_text(PLAN, encoding="utf-8")
            with (patch("tradeplans.conf.ensure_config_file"),
                  patch("tradeplans.cli.commands.strategy.run_live", return_value=0) as run,
                  patch("tradeplans.cli.dispatcher.build_task") as build):
                self.assertEqual(main(["strategy", "run", str(path), "--submit"]), 0)
            self.assertTrue(run.call_args.args[0].submit)
            build.assert_not_called()

    def test_adopt_only_is_not_a_cli_mode(self):
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as exc:
            main(["strategy", "run", "plan.yaml", "--adopt-only"])
        self.assertEqual(exc.exception.code, 2)

    def test_dry_run_and_submit_are_mutually_exclusive(self):
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as exc:
            main(["strategy", "run", "plan.yaml", "--dry-run", "--submit"])
        self.assertEqual(exc.exception.code, 2)

    def test_resume_requires_submit(self):
        with (patch("tradeplans.conf.ensure_config_file") as config,
              redirect_stderr(StringIO()) as errors):
            self.assertEqual(main(["strategy", "run", "plan.yaml", "--resume", "instance"]), 1)
        config.assert_not_called()
        self.assertIn("requires --submit", errors.getvalue())
