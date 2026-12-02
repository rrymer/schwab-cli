"""Tests for the installed application entry point and linear loop."""

import unittest
from unittest.mock import patch

from schwab_cli.main import main, run_loop


class MainEntrypointTests(unittest.TestCase):
    def test_main_preserves_existing_cli_dispatch(self):
        with patch("schwab_cli.cli.main", return_value=7) as cli_main:
            self.assertEqual(main(["--version"]), 7)
            cli_main.assert_called_once_with(["--version"])

    def test_run_loop_keeps_one_runner_and_ticks_sequentially(self):
        class Runner:
            def __init__(self):
                self.calls = 0

            def tick(self):
                self.calls += 1

        runner = Runner()
        run_loop(runner, should_stop=lambda: runner.calls >= 3)
        self.assertEqual(runner.calls, 3)

    def test_run_loop_can_stop_without_any_ticks(self):
        class Runner:
            def tick(self):
                raise AssertionError("should never tick")

        run_loop(Runner(), should_stop=lambda: True)


if __name__ == "__main__":
    unittest.main()
