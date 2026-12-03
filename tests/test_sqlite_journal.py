"""SQLite execution journal tests; no network, no account credentials."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tradeplans.execution.state import EventKind, StrategyEvent
from tradeplans.store import database
from tradeplans.store.journal import SQLiteJournal, JournalError


class JournalTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "test.sqlite3"
        p = patch.object(database, "legacy_db_path", return_value=self.path.with_suffix(".legacy"))
        p.start()
        self.addCleanup(p.stop)
        self.journal = self.session()

    def session(self, instance="instance", definition="hash"):
        return SQLiteJournal(instance, definition, "account", path=self.path)

    def event(self, kind, **data):
        return StrategyEvent(kind=kind, instance_id="instance", definition_hash="hash",
                             step_key="entry", action_path="0.0", invocation_id="invocation",
                             data=data)

    def payload(self, quantity=2, side="BUY"):
        return {"orderLegCollection": [{"instruction": side, "quantity": quantity,
                                        "instrument": {"assetType": "EQUITY", "symbol": "SPY"}}]}

    def reserve(self):
        return self.journal.reserve_order(self.event(EventKind.ACTION_RESERVED, action="BUY",
                                                      target="shares", order_id=None,
                                                      payload=self.payload()))

    def observe(self, quantity, status):
        leg = {**self.payload()["orderLegCollection"][0], "legId": 1}
        snapshot = {"orderId": 42, "status": "WORKING" if status == "PARTIALLY_FILLED" else status,
                    "filledQuantity": quantity, "orderLegCollection": [leg],
                    "orderActivityCollection": [{"activityType": "EXECUTION",
                        "executionLegs": [{"legId": 1, "quantity": quantity}]}] if quantity else []}
        return self.event(EventKind.ORDER_OBSERVED, order_id=42, status=status, snapshot=snapshot)

    def test_activation_lock_and_reopen(self):
        with self.journal:
            self.assertIsNone(self.journal.recover("instance"))
            self.assertEqual(self.journal.activate("entry").sequence, 1)
            with self.assertRaises(JournalError), self.session():
                pass
            with self.assertRaises(JournalError):
                self.journal.activate("entry")
        with self.session() as reopened:
            self.assertEqual(reopened.recover("instance").active_step_key, "entry")
            self.assertEqual(reopened.events()[0].sequence, 1)
        with self.session(definition="different") as reopened:
            with self.assertRaises(JournalError):
                reopened.recover("instance")

    def test_reservation_survives_restart_and_cannot_repeat(self):
        with self.journal:
            self.journal.activate("entry")
            self.assertEqual(self.reserve().sequence, 2)
            with self.assertRaises(JournalError):
                self.reserve()
        with self.session() as reopened:
            self.assertEqual(reopened.recover("instance").unresolved_invocations, ("invocation",))
            with self.assertRaises(JournalError):
                reopened.reserve_order(self.event(EventKind.ACTION_RESERVED, action="BUY",
                    target="shares", order_id=None, payload=self.payload()))

    def test_partial_fill_idempotence_and_terminal_resolution(self):
        with self.journal:
            self.journal.activate("entry")
            self.reserve()
            self.journal.append(self.event(EventKind.ORDER_LINKED, order_id=42))
            partial = self.observe(1, "PARTIALLY_FILLED")
            self.journal.append(partial)
            self.journal.append(partial)
            self.assertEqual(self.journal.owned_legs("shares"), {("EQUITY", "SPY"): 1})
            terminal = self.observe(2, "FILLED")
            self.journal.append(terminal)
            self.journal.append(replace(terminal, kind=EventKind.ACTION_RESOLVED))
            self.assertEqual(self.journal.owned_legs("shares"), {("EQUITY", "SPY"): 2})
            self.assertEqual(self.journal.recover("instance").unresolved_invocations, ())
            with self.assertRaises(JournalError):
                self.journal.append(replace(terminal, kind=EventKind.ACTION_RESOLVED))
        with self.session() as reopened:
            self.assertEqual(reopened.owned_legs("shares"), {("EQUITY", "SPY"): 2})

    def test_regressing_fill_rolls_back(self):
        with self.journal:
            self.journal.activate("entry")
            self.reserve()
            self.journal.append(self.event(EventKind.ORDER_LINKED, order_id=42))
            self.journal.append(self.observe(1, "PARTIALLY_FILLED"))
            before = self.journal.events()
            with self.assertRaises(JournalError):
                self.journal.append(self.observe(0, "WORKING"))
            self.assertEqual(self.journal.events(), before)
            self.assertEqual(self.journal.owned_legs("shares"), {("EQUITY", "SPY"): 1})

    def test_missing_fill_evidence_and_unobserved_resolution(self):
        with self.journal:
            self.journal.activate("entry")
            self.reserve()
            self.journal.append(self.event(EventKind.ORDER_LINKED, order_id=42))
            terminal = self.observe(2, "FILLED")
            with self.assertRaises(JournalError):
                self.journal.append(replace(terminal, kind=EventKind.ACTION_RESOLVED))
            data = dict(terminal.data)
            data["snapshot"] = {**data["snapshot"], "orderActivityCollection": []}
            with self.assertRaises(JournalError):
                self.journal.append(replace(terminal, data=data))
            self.assertEqual(self.journal.owned_legs("shares"), {})

    def test_close_without_owned_exposure_rejected(self):
        with self.journal:
            self.journal.activate("entry")
            with self.assertRaises(JournalError):
                self.journal.reserve_order(self.event(EventKind.ACTION_RESERVED, action="CLOSE",
                    target="shares", order_id=None, payload=self.payload(side="SELL")))
            self.assertEqual(len(self.journal.events()), 1)

    def test_suspension_is_durable(self):
        with self.journal:
            self.journal.activate("entry")
            self.journal.append(self.event(EventKind.RUN_SUSPENDED, reason="uncertain"))
        with self.session() as reopened:
            with self.assertRaises(JournalError):
                reopened.recover("instance")
            with self.assertRaises(JournalError):
                reopened.reserve_order(self.event(EventKind.ACTION_RESERVED, action="BUY",
                    target="shares", order_id=None, payload=self.payload()))


if __name__ == "__main__":
    unittest.main()
