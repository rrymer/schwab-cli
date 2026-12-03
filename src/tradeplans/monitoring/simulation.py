"""Incremental read-only projection of a single dry-run JSONL journal."""
from collections import deque
import json
from pathlib import Path
import sys

from tradeplans.cli.tasks import Task


class SimulationDashboard:
    def __init__(self, path):
        self.path = Path(path).expanduser()
        self.offset = 0
        self.file_identity = None
        self.instance = None
        self.sequence = 0
        self.plan = "-"
        self.step = "-"
        self.status = "Waiting for journal"
        self.tick = 0
        self.quotes = {}
        self.positions = {}
        self.orders = 0
        self.recent = deque(maxlen=8)

    def apply(self, event):
        if not isinstance(event, dict):
            raise ValueError("Expected journal event object")
        kind, data = event.get("kind"), event.get("data")
        if not isinstance(data, dict) or not isinstance(event.get("instance_id"), str):
            raise ValueError("Invalid journal event")
        if event.get("sequence") != self.sequence + 1:
            raise ValueError("Journal sequence gap or duplicate")
        if self.instance is None:
            if kind != "PLAN_VERSION_ACTIVATED" or data.get("simulated") is not True:
                raise ValueError("Expected a dry-run activation event")
            self.instance = event["instance_id"]
            self.plan = data.get("plan", "-")
            self.status = "Running"
        elif event["instance_id"] != self.instance:
            raise ValueError("Dashboard supports one simulation instance per file")
        self.sequence = event["sequence"]
        self.step = event.get("step_key") or self.step
        if kind == "SNAPSHOT_REPLAYED":
            self.tick = data["index"]
            self.quotes = data["snapshot"]
        elif kind == "SIMULATED_ORDER":
            self.orders += 1
            if "quantity_after" in data:
                self.positions[data["target"]] = data["quantity_after"]
            self.recent.append(f'{self.sequence}: {data.get("action")} {data.get("target")} '
                               f'{data.get("outcome")} (qty {data.get("quantity_after", "-")})')
        elif kind == "STEP_ADVANCED":
            self.step = data["destination"]
            self.recent.append(f"{self.sequence}: ADVANCE -> {self.step}")
        elif kind == "LOG_EMITTED":
            self.recent.append(f'{self.sequence}: {data.get("message", "")}')
        elif kind == "RUN_SUSPENDED":
            self.status = "Suspended"
            self.recent.append(f'{self.sequence}: {data.get("reason", "")}')
        elif kind == "PLAYBACK_FINISHED":
            self.status = f'Finished ({data.get("reason")})'
            self.positions = dict(data.get("positions", self.positions))
        elif kind == "RULE_INVOKED":
            self.recent.append(f'{self.sequence}: Rule {data.get("rule_index")} ({data.get("repeat")})')
        # RULE_COMPLETED after ADVANCE carries the originating step.
        if kind == "RULE_COMPLETED" and self.recent and "ADVANCE ->" in self.recent[-1]:
            self.step = self.recent[-1].split("ADVANCE -> ", 1)[1]

    def refresh(self):
        with self.path.open("rb") as stream:
            import os
            stat = os.fstat(stream.fileno())
            identity = (stat.st_dev, stat.st_ino)
            if self.file_identity is not None and (identity != self.file_identity or stat.st_size < self.offset):
                raise ValueError("Journal was replaced or truncated")
            self.file_identity = identity
            stream.seek(self.offset)
            while line := stream.readline():
                if not line.endswith(b"\n"):
                    break
                self.apply(json.loads(line))
                self.offset = stream.tell()

    def render(self):
        lines = [f"SIMULATION | {self.plan}", f"Status: {self.status} | Step: {self.step}",
                 f"Tick: {self.tick} | Events: {self.sequence} | Order actions: {self.orders}",
                 "", "Positions (simulated)"]
        lines.extend(f"  {alias}: {qty:+d}" for alias, qty in sorted(self.positions.items()))
        if not self.positions:
            lines.append("  Flat")
        lines.append("\nLatest synthetic observation")
        lines.extend(f"  {key}: {value}" for key, value in sorted(self.quotes.items()))
        lines.append("\nRecent activity")
        lines.extend(f"  {item}" for item in self.recent)
        lines.append("\nAssumed immediate fills; no real trades or execution P/L.")
        # Journal messages are data, not terminal control sequences.
        return "\n".join("".join(c if c.isprintable() else repr(c)[1:-1] for c in line)
                         for line in "\n".join(lines).split("\n"))


def journal_dashboard_task(path, *, interval=1.0, once=False, in_place=False):
    dashboard = SimulationDashboard(path)

    def update():
        dashboard.refresh()
        prefix = "\x1b[2J\x1b[H" if in_place and not once else ""
        sys.stdout.write(prefix + dashboard.render() + "\n")
        sys.stdout.flush()
        return once or dashboard.status.startswith("Finished") or dashboard.status == "Suspended"

    return Task(update, interval)
