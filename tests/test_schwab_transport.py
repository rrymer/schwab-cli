"""Credential-free Schwab transport tests. No actual HTTP requests."""
import io
import json
import unittest
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError, URLError
from http.client import RemoteDisconnected

from tradeplans.brokers.schwab import transport as t
from tradeplans import conf


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.opener = MagicMock()
        self.build = patch.object(t, "build_opener", return_value=self.opener).start()
        self.addCleanup(patch.stopall)
        self.token = patch.object(t, "get_access_token", return_value="synthetic").start()
        self.transport = t.SchwabHTTPTransport("FAKE/HASH")
        self.url = t.BASE_URL + "/accounts/FAKE%2FHASH/orders"

    def respond(self, status, *, location=None, body=b""):
        response = MagicMock()
        response.read.return_value = body
        response.getcode.return_value = status
        response.headers = {} if location is None else {"Location": location}
        self.opener.open.return_value.__enter__.return_value = response
        return response

    def test_construction_is_inert(self):
        self.token.assert_not_called()
        self.opener.open.assert_not_called()
        self.assertIsInstance(self.build.call_args.args[0], t._NoRedirect)

    def test_unique_account_resolved_once(self):
        with patch.object(t, "account_numbers", return_value="FAKE/HASH") as lookup:
            bound = t.SchwabHTTPTransport.from_unique_account()
            self.respond(200, body=b'{"orderId":42,"status":"WORKING"}')
            bound.get_order(42)
            bound.get_order(42)
        lookup.assert_called_once()
        self.assertEqual(self.token.call_count, 2)

    def test_place_order(self):
        self.respond(201, location=self.url + "/42")
        payload = {"orderType": "LIMIT", "price": "1.25"}
        self.assertEqual(self.transport.place_order(payload), 42)
        self.opener.open.assert_called_once()
        req = self.opener.open.call_args.args[0]
        self.assertEqual(req.full_url, self.url)
        self.assertEqual(req.get_method(), "POST")
        self.assertEqual(json.loads(req.data), payload)
        self.assertEqual(req.get_header("Authorization"), "Bearer synthetic")
        self.assertEqual(req.get_header("Content-type"), "application/json")
        self.assertEqual(self.opener.open.call_args.kwargs["timeout"], conf.HTTP_TIMEOUT_SECONDS)

    def test_absolute_path_location(self):
        self.respond(201, location="/trader/v1/accounts/FAKE%2FHASH/orders/42")
        self.assertEqual(self.transport.place_order({"orderType": "MARKET"}), 42)

    def test_invalid_locations_are_ambiguous_without_retry(self):
        for location in (None, "", self.url + "/0", self.url + "/-1",
                         self.url + "/" + str(2**63), self.url + "/42?x=1",
                         self.url + "/42#x", self.url.replace("FAKE%2FHASH", "OTHER") + "/42",
                         self.url.replace("https:", "http:") + "/42",
                         "https://example.com/trader/v1/accounts/FAKE%2FHASH/orders/42",
                         "/42"):
            with self.subTest(location=location):
                self.opener.reset_mock()
                self.respond(201, location=location)
                with self.assertRaises(t.SchwabOutcomeUnknown):
                    self.transport.place_order({"orderType": "MARKET"})
                self.opener.open.assert_called_once()

    def test_get_order(self):
        self.respond(200, body=b'{"orderId":42,"status":"WORKING"}')
        self.assertEqual(self.transport.get_order(42)["status"], "WORKING")
        req = self.opener.open.call_args.args[0]
        self.assertEqual(req.get_method(), "GET")
        self.assertEqual(req.full_url, self.url + "/42")
        self.assertIsNone(req.data)

    def test_get_rejects_invalid_response(self):
        for body in (b"not json", b"[]", b'{"orderId":true,"status":"WORKING"}',
                     b'{"orderId":43,"status":"FILLED"}', b'{"orderId":42}'):
            with self.subTest(body=body):
                self.respond(200, body=body)
                with self.assertRaises(t.SchwabResponseError):
                    self.transport.get_order(42)

    def test_cancel_uses_delete_without_body(self):
        self.respond(200)
        self.assertIsNone(self.transport.cancel_order(42))
        req = self.opener.open.call_args.args[0]
        self.assertEqual(req.get_method(), "DELETE")
        self.assertEqual(req.full_url, self.url + "/42")
        self.assertIsNone(req.data)

    def test_invalid_input_never_reaches_network(self):
        for order_id in (True, 0, -1, 2**63, "42"):
            for operation in (self.transport.get_order, self.transport.cancel_order):
                with self.subTest(order_id=order_id, operation=operation):
                    with self.assertRaises(ValueError):
                        operation(order_id)
        with self.assertRaises(ValueError):
            self.transport.place_order({"price": float("nan")})
        self.opener.open.assert_not_called()
        self.token.assert_not_called()

    def test_rejection_and_ambiguity_do_not_retry(self):
        for status in (400, 401, 403, 404, 302, 429, 500, 503):
            for operation in (lambda: self.transport.place_order({"orderType": "MARKET"}),
                              lambda: self.transport.cancel_order(42)):
                with self.subTest(status=status, operation=operation):
                    self.opener.reset_mock()
                    self.opener.open.side_effect = HTTPError(
                        self.url, status, "secret", {}, io.BytesIO(b"secret body"))
                    error = t.SchwabRequestRejected if status in (400, 401, 403, 404) else t.SchwabOutcomeUnknown
                    with self.assertRaises(error) as caught:
                        operation()
                    self.assertNotIn("secret", str(caught.exception))
                    self.assertNotIn("FAKE", str(caught.exception))
                    self.opener.open.assert_called_once()

    def test_network_failures_are_ambiguous(self):
        for failure in (TimeoutError("secret"), URLError("secret"), RemoteDisconnected("secret")):
            for operation in (lambda: self.transport.place_order({"orderType": "MARKET"}),
                              lambda: self.transport.cancel_order(42)):
                with self.subTest(failure=failure, operation=operation):
                    self.opener.reset_mock()
                    self.opener.open.side_effect = failure
                    with self.assertRaises(t.SchwabOutcomeUnknown) as caught:
                        operation()
                    self.assertNotIn("secret", str(caught.exception))
                    self.opener.open.assert_called_once()

    def test_unexpected_success_is_ambiguous(self):
        self.respond(202, location=self.url + "/42")
        with self.assertRaises(t.SchwabOutcomeUnknown):
            self.transport.place_order({"orderType": "MARKET"})
        self.opener.open.assert_called_once()


if __name__ == "__main__":
    unittest.main()
