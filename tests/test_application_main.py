"""Tests for the installed application entry point."""

import unittest
from unittest.mock import patch

from tradeplans.cli.main import main


class MainEntrypointTests(unittest.TestCase):
    def test_main_preserves_existing_cli_dispatch(self):
        with patch("tradeplans.cli.dispatcher.main", return_value=7) as cli_main:
            self.assertEqual(main(["--version"]), 7)
            cli_main.assert_called_once_with(["--version"])


if __name__ == "__main__":
    unittest.main()
