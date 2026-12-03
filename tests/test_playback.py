"""Offline playback accepts JSON and streamed gzip JSON Lines."""
from contextlib import redirect_stdout
import gzip
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tradeplans.cli.main import main
from tradeplans.execution.playback import snapshots
from tests.test_dry_run_and_tail import PLAN


class PlaybackTests(unittest.TestCase):
    def test_inline_object_and_array(self):
        self.assertEqual(list(snapshots(inline='{"xyz.ask":100}')), [{"xyz.ask": 100}])
        self.assertEqual(list(snapshots(inline='[{},{"xyz.ask":101}]')), [{}, {"xyz.ask": 101}])

    def test_gzip_json_and_jsonl(self):
        with TemporaryDirectory() as root:
            for name, data in (("data.json.gz", '[{"xyz.ask":100},{}]'),
                               ("data.jsonl.gz", '{"xyz.ask":100}\n{}\n')):
                path = Path(root) / name
                with gzip.open(path, "wt", encoding="utf-8") as stream:
                    stream.write(data)
                self.assertEqual(list(snapshots(path=path)), [{"xyz.ask": 100}, {}])

    def test_invalid_snapshot_rejected(self):
        for data in ('{"x":NaN}', '{"x":"100"}', '{"x":1,"x":2}', '[3]'):
            with self.subTest(data=data), self.assertRaises(ValueError):
                list(snapshots(inline=data))

    def test_offline_cli_never_fetches_live_data_or_sleeps(self):
        with TemporaryDirectory() as root:
            path = Path(root) / "plan.yaml"
            path.write_text(PLAN, encoding="utf-8")
            with (patch("tradeplans.conf.ensure_config_file") as config,
                  patch("tradeplans.execution.simulation.schwab_snapshot") as snapshot,
                  patch("tradeplans.cli.tasks.time.sleep") as sleep,
                  patch("tradeplans.store.database.connect") as connect,
                  redirect_stdout(StringIO()) as out):
                self.assertEqual(main(["strategy", "run", str(path), "--dry-run",
                                       "--data", "[{},{}]"]), 0)
            config.assert_not_called()
            snapshot.assert_not_called()
            sleep.assert_not_called()
            connect.assert_not_called()
        events = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual(events[-1]["kind"], "PLAYBACK_FINISHED")
        self.assertEqual(events[-1]["data"]["reason"], "terminal")
        self.assertEqual(events[-1]["data"]["snapshots"], 1)
        self.assertEqual(events[-1]["data"]["positions"], {"shares": 0})

    def test_requires_dry_run(self):
        with patch("tradeplans.conf.ensure_config_file") as config:
            self.assertEqual(main(["strategy", "run", "plan.yaml", "--data", "{}"]), 1)
        config.assert_not_called()
