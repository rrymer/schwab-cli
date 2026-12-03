"""Credential-free dashboard command and companion dispatch tests."""
import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import Mock, patch

from tradeplans import conf
from tradeplans.cli.dispatcher import build_parser, main
from tradeplans.cli.tasks import Task


class DashboardTests(unittest.TestCase):
    def test_dashboard_defaults(self):
        args = build_parser().parse_args(["dashboard"])
        self.assertEqual(args.interval, conf.POSITION_POLL_SECONDS)
        self.assertFalse(args.once)
        self.assertFalse(args.technicals)
        self.assertFalse(args.include_ids)
        self.assertFalse(args.in_place)

    def test_dashboard_dispatch_reuses_position_monitor(self):
        update = Mock(return_value=True)
        with (patch("tradeplans.conf.ensure_config_file"),
              patch("tradeplans.cli.commands.dashboard.position_task",
                    return_value=Task(update, 2)) as factory):
            self.assertEqual(main(["dashboard", "--once", "--interval", "2",
                                   "--technicals", "--include-ids", "--in-place"]), 0)
        factory.assert_called_once_with(interval=2, once=True, include_ids=True,
                                        in_place=True, show_technicals=True)
        update.assert_called_once()

    def test_strategy_dashboard_once(self):
        primary = Mock(return_value=True)
        companion = Mock(return_value=False)
        with (patch("tradeplans.conf.ensure_config_file"),
              patch("tradeplans.cli.commands.strategy.run_task", return_value=Task(primary, 5)),
              patch("tradeplans.cli.commands.dashboard.position_task",
                    return_value=Task(companion, 15)) as dashboard):
            self.assertEqual(main(["strategy", "run", "plan.yaml", "--dashboard",
                                   "--dashboard-interval", "15", "--once"]), 0)
        dashboard.assert_called_once_with(interval=15, once=True, in_place=False)
        primary.assert_called_once()
        companion.assert_called_once()

    def test_submit_rejected_before_dashboard(self):
        with patch("tradeplans.cli.commands.dashboard.position_task") as dashboard:
            self.assertEqual(main(["strategy", "run", "plan.yaml", "--dashboard", "--submit"]), 1)
        dashboard.assert_not_called()
