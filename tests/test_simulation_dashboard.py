"""Simulation dashboard and file journal tests."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tradeplans.cli.main import main
from tradeplans.monitoring.simulation import SimulationDashboard
from tests.test_dry_run_and_tail import PLAN


class SimulationDashboardTests(unittest.TestCase):
    def test_file_journal_and_offline_dashboard(self):
        with TemporaryDirectory() as root:
            plan = Path(root) / "plan.yaml"
            plan.write_text(PLAN, encoding="utf-8")
            journal = Path(root) / "run.jsonl"
            args = ["strategy", "run", str(plan), "--dry-run",
                    "--data", "[{},{}]", "--journal", str(journal)]
            with (patch("tradeplans.conf.ensure_config_file") as config,
                  redirect_stdout(StringIO()) as output):
                self.assertEqual(main(args), 0)
                self.assertEqual(output.getvalue(), "")
                self.assertEqual(main(["dashboard", "--journal", str(journal), "--once"]), 0)
            config.assert_not_called()
            self.assertIn("Finished (terminal)", output.getvalue())
            self.assertIn("Step: done", output.getvalue())
            self.assertIn("shares: +0", output.getvalue())
            original = journal.read_bytes()
            self.assertEqual(main(args), 1)
            self.assertEqual(journal.read_bytes(), original)

    def test_partial_line_deferred_and_no_duplicate_events(self):
        with TemporaryDirectory() as root:
            path = Path(root) / "run.jsonl"
            event = {"instance_id": "test", "sequence": 1, "step_key": "enter",
                     "kind": "PLAN_VERSION_ACTIVATED",
                     "data": {"simulated": True, "plan": "test"}}
            path.write_text(json.dumps(event), encoding="utf-8")
            dashboard = SimulationDashboard(path)
            dashboard.refresh()
            self.assertEqual(dashboard.sequence, 0)
            with path.open("a", encoding="utf-8") as stream:
                stream.write("\n")
            dashboard.refresh()
            dashboard.refresh()
            self.assertEqual(dashboard.sequence, 1)

    def test_integrated_dashboard_final_frame(self):
        with TemporaryDirectory() as root:
            plan = Path(root) / "plan.yaml"
            plan.write_text(PLAN, encoding="utf-8")
            journal = Path(root) / "run.jsonl"
            with redirect_stdout(StringIO()) as output:
                self.assertEqual(main(["strategy", "run", str(plan), "--dry-run",
                    "--data", "[{},{}]", "--journal", str(journal), "--dashboard"]), 0)
            self.assertIn("Finished (terminal)", output.getvalue())
            self.assertIn("Step: done", output.getvalue())
