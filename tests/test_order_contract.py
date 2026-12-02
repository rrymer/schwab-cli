"""Order ABC contract tests: status interpretation belongs to broker adapters."""
import unittest
from unittest.mock import Mock

from schwab_cli.execution.state import Journal, EventKind, StrategyEvent

from schwab_cli.tradeplans.core import Order, OrderStatus


class StatusOrder(Order):
    def __init__(self, state, interpreter=lambda state: state["status"]):
        super().__init__(journal=Mock(spec=Journal))
        self.state = state
        self.interpreter = interpreter
        self.reads = 0

    @property
    def source_action(self):
        return None

    def get_state(self):
        self.reads += 1
        return self.state

    def _interpret_status(self, state):
        return self.interpreter(state)

    def reserve(self):
        pass

    def submit(self):
        pass

    def record_status(self, status):
        pass

    def filled(self):
        pass

    def rejected(self):
        pass

    def closed(self):
        pass

    def cancel(self):
        pass


class OrderContractTests(unittest.TestCase):
    def test_order_abstract_methods_required(self):
        with self.assertRaises(TypeError):
            Order()

        class MissingInterpreter(StatusOrder):
            _interpret_status = Order._interpret_status

        with self.assertRaises(TypeError):
            MissingInterpreter({"status": OrderStatus.FILLED})

    def test_order_emits_events_to_injected_journal(self):
        from dataclasses import replace
        order = StatusOrder({"status": OrderStatus.WORKING})
        event = StrategyEvent(kind=EventKind.ORDER_OBSERVED,
                              instance_id="inst-1", definition_hash="hash-1",
                              invocation_id="inv-1", data={"status": "WORKING"})
        saved = replace(event, sequence=1)
        order.journal.append.return_value = saved
        self.assertIs(order.emit_event(event), saved)
        order.journal.append.assert_called_once_with(event)

    def test_get_status_delegates_to_interpreter(self):
        order = StatusOrder({"status": "broker-filled"},
                            interpreter=lambda state: OrderStatus.FILLED
                            if state["status"] == "broker-filled" else None)
        self.assertIs(order.get_status(), OrderStatus.FILLED)
        self.assertEqual(order.reads, 1)

    def test_invalid_interpretation_fails_closed(self):
        for value in ("FILLED", "UNKNOWN", None):
            with self.subTest(value=value):
                order = StatusOrder({"status": value}, interpreter=lambda _: value)
                with self.assertRaisesRegex(ValueError, "invalid normalized status"):
                    order.get_status()

    def test_invalid_state_fails_closed(self):
        order = StatusOrder("not-a-mapping")
        with self.assertRaisesRegex(TypeError, "mapping"):
            order.get_status()


if __name__ == "__main__":
    unittest.main()
