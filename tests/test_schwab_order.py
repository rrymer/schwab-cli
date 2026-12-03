import unittest
from dataclasses import replace
from unittest.mock import Mock

from tradeplans.execution.broker import ExecutionContext, ReservationJournal, order_factory
from tradeplans.brokers.schwab.order import SchwabOrder, build_payload, schwab_order_factory
from tradeplans.execution.state import EventKind, StdoutJournal
from tradeplans.strategy.contracts import Equity
from tradeplans.strategy.core import (
    Buy, EquityPosition, OrderInstruction, OrderKind, OrderSpec, OrderStatus,
    TimeInForce,
)


class MemoryReservationJournal(ReservationJournal):
    # Test double only; never configure this in production.
    durable = True

    def __init__(self):
        self.events = []

    def append(self, event):
        result = replace(event, sequence=len(self.events) + 1)
        self.events.append(result)
        return result

    def reserve_order(self, event):
        if any(e.invocation_id == event.invocation_id for e in self.events):
            raise RuntimeError("Duplicate invocation")
        return self.append(event)


class SchwabOrderTests(unittest.TestCase):
    def setUp(self):
        self.context = ExecutionContext(instance_id="instance", definition_hash="hash",
                                        step_key="entry", action_path="0/0", invocation_id="one")
        spec = OrderSpec(OrderKind.MARKET, TimeInForce.DAY)
        action = Buy(target="stock", sizing=2, order=spec)
        self.instruction = OrderInstruction(
            action=action, position=EquityPosition(alias="stock", symbol=Equity("SPY")),
            quantity=2, kind=spec.kind, tif=spec.tif)
        self.transport = Mock()
        self.transport.place_order.return_value = 123
        self.ownership = Mock()
        self.journal = MemoryReservationJournal()
        self.factory = schwab_order_factory(transport=self.transport, ownership=self.ownership,
                                            context=lambda _: self.context)

    def test_factory_is_inert(self):
        order = self.factory(self.instruction, self.journal)
        self.assertIsInstance(order, SchwabOrder)
        self.assertIs(order.journal, self.journal)
        self.assertEqual(self.journal.events, [])
        self.assertEqual(self.transport.mock_calls, [])
        self.assertEqual(self.ownership.mock_calls, [])

    def test_decorator_resolves_context_per_invocation(self):
        second = replace(self.context, invocation_id="two")
        provider = Mock(side_effect=[self.context, second])
        builder = Mock(side_effect=lambda instruction, journal, identity:
                       SchwabOrder(instruction, journal=journal, context=identity,
                                   transport=self.transport, ownership=self.ownership))
        factory = order_factory(provider)(builder)
        provider.assert_not_called()
        builder.assert_not_called()
        first_order = factory(self.instruction, self.journal)
        second_order = factory(self.instruction, self.journal)
        self.assertIs(first_order.context, self.context)
        self.assertIs(second_order.context, second)
        self.assertEqual(provider.call_count, 2)
        builder.assert_any_call(self.instruction, self.journal, self.context)
        builder.assert_called_with(self.instruction, self.journal, second)

    def test_decorator_rejects_invalid_context_before_build(self):
        builder = Mock()
        factory = order_factory(lambda _: None)(builder)
        with self.assertRaisesRegex(TypeError, "Expected ExecutionContext"):
            factory(self.instruction, self.journal)
        builder.assert_not_called()

    def test_decorator_rejects_non_order(self):
        factory = order_factory(lambda _: self.context)(lambda *_: object())
        with self.assertRaisesRegex(TypeError, "Expected Order"):
            factory(self.instruction, self.journal)

    def test_decorator_rejects_journal_mismatch(self):
        other = MemoryReservationJournal()
        factory = order_factory(lambda _: self.context)(
            lambda instruction, journal, identity: self.factory(instruction, other)
        )
        with self.assertRaisesRegex(ValueError, "Journal mismatch"):
            factory(self.instruction, self.journal)

    def test_equity_payload(self):
        self.assertEqual(build_payload(self.instruction), {
            "session": "NORMAL", "duration": "DAY", "orderType": "MARKET",
            "orderStrategyType": "SINGLE", "orderLegCollection": [
                {"instruction": "BUY", "quantity": 2,
                 "instrument": {"symbol": "SPY", "assetType": "EQUITY"}}]})

    def test_diagnostic_journal_cannot_reserve(self):
        order = self.factory(self.instruction, StdoutJournal())
        with self.assertRaises(RuntimeError):
            order.reserve()
        with self.assertRaises(RuntimeError):
            order.submit()
        self.assertEqual(self.transport.mock_calls, [])

    def test_lifecycle(self):
        order = self.factory(self.instruction, self.journal)
        with self.assertRaises(RuntimeError):
            order.submit()
        order.reserve()
        order.submit()
        self.transport.get_order.return_value = {
            "orderId": 123, "status": "WORKING", "filledQuantity": 1}
        status = order.get_status()
        self.assertIs(status, OrderStatus.PARTIALLY_FILLED)
        order.record_status(status)
        with self.assertRaises(RuntimeError):
            order.filled()
        self.transport.get_order.return_value = {
            "orderId": 123, "status": "FILLED", "filledQuantity": 2}
        order.record_status(order.get_status())
        order.filled()
        self.assertEqual([e.kind for e in self.journal.events], [
            EventKind.ACTION_RESERVED, EventKind.ORDER_LINKED,
            EventKind.ORDER_OBSERVED, EventKind.ORDER_OBSERVED, EventKind.ACTION_RESOLVED])
        self.assertTrue(all(e.invocation_id == "one" for e in self.journal.events))
        with self.assertRaises(RuntimeError):
            order.submit()
        self.transport.place_order.assert_called_once()

    def test_ambiguous_submission_never_retried(self):
        order = self.factory(self.instruction, self.journal)
        order.reserve()
        self.transport.place_order.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            order.submit()
        with self.assertRaises(RuntimeError):
            order.submit()
        self.transport.place_order.assert_called_once()
        self.assertEqual(len(self.journal.events), 1)

    def test_duplicate_invocation(self):
        self.factory(self.instruction, self.journal).reserve()
        with self.assertRaises(RuntimeError):
            self.factory(self.instruction, self.journal).reserve()
        self.assertEqual(self.transport.mock_calls, [])


if __name__ == "__main__":
    unittest.main()
