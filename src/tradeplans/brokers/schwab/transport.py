"""Account-bound Schwab Trader API transport.

This module owns HTTP requests and wire response validation, not strategy
authorization or lifecycle semantics. Writes are never retried or redirected.
Constructing the transport performs no broker I/O.
"""
from __future__ import annotations

from http.client import HTTPException
import json
from typing import Any, Mapping, Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import quote, unquote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from tradeplans import conf
from .api import BASE_URL, SchwabAPIError, account_numbers
from .auth import get_access_token


class SchwabTransport(Protocol):
    """Account-bound transport; writes must never retry automatically."""

    def place_order(self, payload: Mapping[str, Any]) -> int: ...
    def get_order(self, order_id: int) -> Mapping[str, Any]: ...
    def cancel_order(self, order_id: int) -> None: ...


class SchwabRequestRejected(SchwabAPIError):
    """The HTTP request was rejected; not an order lifecycle status."""

    def __init__(self, method: str, status: int):
        self.status = status
        super().__init__(f"Schwab rejected {method} request (HTTP {status})")


class SchwabOutcomeUnknown(SchwabAPIError):
    """A write may have taken effect. Reconcile before any new attempt."""


class SchwabResponseError(SchwabAPIError):
    """A read did not return a valid authoritative response."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _validate_order_id(order_id: int) -> None:
    if type(order_id) is not int or not 0 < order_id < 2**63:
        raise ValueError("Order ID must be a positive Schwab int64 order ID")


class SchwabHTTPTransport:
    """One immutable account binding; fresh access token for each request.

    A caller may resolve the unique account with from_unique_account()
    explicitly. No HTTP effect is authorized by construction.
    """

    def __init__(self, account_hash: str) -> None:
        if (not isinstance(account_hash, str) or not account_hash.strip()
                or any(ord(c) < 33 or ord(c) == 127 for c in account_hash)
                or account_hash in (".", "..")):
            raise ValueError("A valid encrypted Schwab account ID is required")
        self._account_hash = account_hash
        self._orders_url = f"{BASE_URL}/accounts/{quote(account_hash, safe='')}/orders"
        self._opener = build_opener(_NoRedirect())

    @classmethod
    def from_unique_account(cls) -> SchwabHTTPTransport:
        """Resolve the configured account once, not once per order request."""
        return cls(account_numbers())

    @staticmethod
    def _unknown(method: str, reason: str) -> SchwabOutcomeUnknown:
        return SchwabOutcomeUnknown(
            f"Schwab {method} outcome unknown ({reason}); reconcile before retrying"
        )

    def _request(self, method: str, url: str, *, expected: int,
                 data: bytes | None = None) -> Any:
        write = method != "GET"
        headers = {"Authorization": f"Bearer {get_access_token()}",
                   "Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = Request(url, data=data, headers=headers, method=method)
        try:
            with self._opener.open(request, timeout=conf.HTTP_TIMEOUT_SECONDS) as response:
                if response.getcode() != expected:
                    if write:
                        raise self._unknown(method, "unexpected success status")
                    raise SchwabResponseError("Unexpected Schwab GET status")
                if method == "POST":
                    return self._order_id_from_location(response.headers.get("Location"))
                if method == "GET":
                    return json.load(response)
                # DELETE acceptance is not terminal cancellation evidence.
                return None
        except HTTPError as exc:
            status = exc.code
            exc.close()
            # Only documented explicit client rejections are classified here.
            # Even a rejected cancellation does not establish target order status.
            if status in (400, 401, 403, 404):
                raise SchwabRequestRejected(method, status) from None
            if write:
                raise self._unknown(method, f"HTTP {status}") from None
            raise SchwabResponseError(f"Schwab GET failed (HTTP {status})") from None
        except (URLError, OSError, HTTPException) as exc:
            if write:
                raise self._unknown(method, type(exc).__name__) from None
            raise SchwabResponseError("Schwab GET transport failure") from None
        except (ValueError, UnicodeError):
            if write:
                raise self._unknown(method, "invalid response") from None
            raise SchwabResponseError("Invalid Schwab GET response") from None

    def _order_id_from_location(self, location: str | None) -> int:
        # Accept an absolute HTTPS URL on the expected origin or an absolute
        # path. Never follow Location or trust an ID from a different account.
        if not isinstance(location, str) or not location or location != location.strip():
            raise self._unknown("POST", "missing or invalid Location")
        try:
            parsed = urlsplit(location)
            base = urlsplit(BASE_URL)
            if (parsed.query or parsed.fragment
                    or (parsed.scheme or parsed.netloc)
                    and (parsed.scheme != base.scheme or parsed.netloc != base.netloc)):
                raise ValueError
            parts = parsed.path.split("/")
            expected = urlsplit(self._orders_url).path.split("/")
            if (len(parts) != len(expected) + 1
                    or [unquote(p) for p in parts[:-1]] != [unquote(p) for p in expected]
                    or not parts[-1].isascii() or not parts[-1].isdigit()):
                raise ValueError
            order_id = int(parts[-1])
            _validate_order_id(order_id)
            return order_id
        except ValueError:
            raise self._unknown("POST", "invalid Location") from None

    def place_order(self, payload: Mapping[str, Any]) -> int:
        """Submit exactly one POST; a missing ID is an ambiguous outcome."""
        if not isinstance(payload, Mapping) or not payload:
            raise ValueError("Order payload must be a nonempty mapping")
        data = json.dumps(dict(payload), allow_nan=False).encode("utf-8")
        return self._request("POST", self._orders_url, expected=201, data=data)

    def get_order(self, order_id: int) -> Mapping[str, Any]:
        _validate_order_id(order_id)
        result = self._request("GET", f"{self._orders_url}/{order_id}", expected=200)
        if (not isinstance(result, dict) or type(result.get("orderId")) is not int
                or result["orderId"] != order_id
                or not isinstance(result.get("status"), str) or not result["status"].strip()):
            raise SchwabResponseError("Unexpected Schwab order response")
        return result

    def cancel_order(self, order_id: int) -> None:
        """Submit exactly one DELETE; caller must still reconcile order state."""
        _validate_order_id(order_id)
        self._request("DELETE", f"{self._orders_url}/{order_id}", expected=200)
