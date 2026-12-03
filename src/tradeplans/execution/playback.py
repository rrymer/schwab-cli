"""Offline synthetic observation playback, including streamed compressed JSONL."""
from contextlib import closing
import gzip
import json
import math
from pathlib import Path

from tradeplans.cli.errors import CommandError
from tradeplans.cli.tasks import Task
from tradeplans.execution.state import EventKind


def _validate(value):
    if not isinstance(value, dict):
        raise ValueError("Each snapshot must be a JSON object")
    for key, item in value.items():
        if not isinstance(key, str) or not key or type(item) not in (int, float, bool):
            raise ValueError("Snapshot values must be finite numbers or booleans")
        if type(item) is float and not math.isfinite(item):
            raise ValueError("Snapshot values must be finite")
    return value


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def _decode(source):
    return json.loads(source, object_pairs_hook=_unique)


def snapshots(*, inline=None, path=None):
    if (inline is None) == (path is None):
        raise ValueError("Select exactly one synthetic data source")
    if inline is not None:
        data = _decode(inline)
        for item in data if isinstance(data, list) else [data]:
            yield _validate(item)
        return
    source = Path(path).expanduser()
    compressed = source.suffix.lower() == ".gz"
    suffix = (source.with_suffix("") if compressed else source).suffix.lower()
    if suffix not in (".json", ".jsonl", ".ndjson"):
        raise ValueError("Expected .json, .jsonl or .ndjson, optionally .gz")
    opener = gzip.open if compressed else open
    with opener(source, "rt", encoding="utf-8") as stream:
        if suffix == ".json":
            data = _decode(stream.read())
            for item in data if isinstance(data, list) else [data]:
                yield _validate(item)
        else:
            for line_number, line in enumerate(stream, 1):
                if not line.strip():
                    continue
                try:
                    yield _validate(_decode(line))
                except ValueError as exc:
                    raise ValueError(f"Snapshot line {line_number}: {exc}") from exc


class Playback:
    def __init__(self, runner, *, inline=None, path=None, once=False):
        self.runner = runner
        self.source = snapshots(inline=inline, path=path)
        self.once = once
        self.count = 0
        self.started = False

    def close(self):
        self.source.close()

    def finish(self, reason):
        self.runner._record(EventKind.PLAYBACK_FINISHED, data={
            "simulated": True, "reason": reason, "snapshots": self.count,
            "terminal": self.runner.get_step().is_terminal,
            "positions": dict(self.runner.simulated_positions),
        })
        return True

    def update(self):
        if not self.started:
            self.runner._record(EventKind.PLAN_VERSION_ACTIVATED, data={
                "simulated": True, "plan": self.runner.strategy.id, "offline": True,
            })
            self.started = True
        if self.runner.get_step().is_terminal:
            return self.finish("terminal")
        try:
            sample = next(self.source)
        except StopIteration:
            if not self.count:
                raise ValueError("Synthetic data contains no snapshots")
            return self.finish("exhausted")
        self.count += 1
        context = {}
        for alias in self.runner.strategy.positions:
            qty = self.runner.simulated_positions.get(alias, 0)
            context[f"positions.{alias}.quantity"] = qty
            context[f"positions.{alias}.is_flat"] = qty == 0
        context.update(sample)
        self.runner._record(EventKind.SNAPSHOT_REPLAYED, data={
            "simulated": True, "index": self.count, "snapshot": sample,
        })
        self.runner.update(context)
        if self.runner.suspended:
            raise CommandError(self.runner.suspend_reason)
        if self.runner.get_step().is_terminal:
            return self.finish("terminal")
        if self.once:
            return self.finish("once")
        return False


def playback_task(runner, *, inline=None, path=None, once=False):
    playback = Playback(runner, inline=inline, path=path, once=once)
    return Task(playback.update, 1.0)


def run_playback(task):
    # Finite offline replay is deliberately unpaced. Close the iterator even
    # when the plan terminates early or a snapshot raises.
    with closing(task.update.__self__):
        while not task.update():
            pass
