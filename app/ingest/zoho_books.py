"""Read-only Zoho Books (API v3) client and mapping into the agent's tables, defensively (Day 13).

Handles a flaky API without crashing the caller:
- 429 rate limit -> waits (Retry-After, capped) and retries, up to max_retries;
- 401 expired access token -> asks the token provider for a fresh token ONCE, then retries;
- 5xx or network errors -> short backoff and retry;
- empty or missing payload -> an empty list, not an error;
- anything still failing -> ZohoBooksError with a plain message that never contains the token.

Only GET requests are made: the agent never changes the client's books. Credentials are not stored
here: the caller passes a get_token(refresh: bool) function that reads them from .env (OAuth refresh
token, client ID and secret), so nothing secret ever lands in the repo or in logs.
"""
import time
from collections.abc import Callable
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx

DEFAULT_BASE_URL = "https://www.zohoapis.in/books/v3"
MAX_WAIT_SECONDS = 60
STATUS_MAP = {"draft": "Draft", "void": "Cancelled", "paid": "Paid", "partially_paid": "Partially Paid"}


class ZohoBooksError(RuntimeError):
    """The data could not be fetched. The message is safe to show (no tokens, no internals)."""


class ZohoBooksClient:
    def __init__(self, organization_id: str, get_token: Callable[[bool], str], *, base_url: str = DEFAULT_BASE_URL,
                 transport: httpx.BaseTransport | None = None, max_retries: int = 3,
                 sleep: Callable[[float], None] = time.sleep, timeout: float = 20.0):
        if not organization_id:
            raise ZohoBooksError("The Zoho Books organization ID is not set.")
        self.organization_id, self.get_token, self.max_retries, self.sleep = (
            organization_id, get_token, max_retries, sleep)
        self.http = httpx.Client(base_url=base_url, transport=transport, timeout=timeout)
        self._token: str | None = None

    def _get(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        refreshed = False
        for attempt in range(self.max_retries + 1):
            if self._token is None:
                self._token = self.get_token(False)
            try:
                response = self.http.get(path, params={**params, "organization_id": self.organization_id},
                                         headers={"Authorization": f"Zoho-oauthtoken {self._token}"})
            except httpx.HTTPError:
                if attempt < self.max_retries:
                    self.sleep(min(2 ** attempt, MAX_WAIT_SECONDS))
                    continue
                raise ZohoBooksError("Zoho Books could not be reached. Check the network and try again.") from None
            if response.status_code == 401:
                if refreshed:
                    raise ZohoBooksError("Zoho Books refused the access token even after a refresh. "
                                         "Reconnect the Zoho Books account.")
                self._token, refreshed = self.get_token(True), True
                continue
            if response.status_code == 429:
                if attempt < self.max_retries:
                    self.sleep(self._retry_after(response, attempt))
                    continue
                raise ZohoBooksError("Zoho Books rate limit reached. Try again later.")
            if response.status_code >= 500:
                if attempt < self.max_retries:
                    self.sleep(min(2 ** attempt, MAX_WAIT_SECONDS))
                    continue
                raise ZohoBooksError(f"Zoho Books is not available right now (HTTP {response.status_code}).")
            if response.status_code != 200:
                raise ZohoBooksError(f"Zoho Books refused the request (HTTP {response.status_code}).")
            if not response.content.strip():
                return {}
            try:
                body = response.json()
            except ValueError:
                raise ZohoBooksError("Zoho Books sent a reply that is not JSON.") from None
            return body if isinstance(body, dict) else {}
        raise ZohoBooksError("Zoho Books did not answer after several tries. Try again later.")

    @staticmethod
    def _retry_after(response: httpx.Response, attempt: int) -> float:
        try:
            wait = float(response.headers.get("Retry-After", ""))
        except ValueError:
            wait = 2 ** attempt
        return max(0.0, min(wait, MAX_WAIT_SECONDS))

    def list_all(self, resource: str, key: str | None = None, params: dict[str, Any] | None = None,
                 max_pages: int = 100) -> list[dict[str, Any]]:
        """Every record of a list endpoint (e.g. "invoices", "customerpayments"), following pages.
        An empty or missing list is []."""
        key, rows = key or resource, []
        for page in range(1, max_pages + 1):
            body = self._get(f"/{resource}", {**(params or {}), "page": page, "per_page": 200})
            batch = body.get(key) or []
            rows.extend(r for r in batch if isinstance(r, dict))
            if not (body.get("page_context") or {}).get("has_more_page"):
                break
        return rows

    def close(self) -> None:
        self.http.close()


# ---------------------------------------------------------------- mapping into the agent's tables

def _money(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return None


def _tax(invoice: dict, kind: str) -> Decimal | None:
    taxes = invoice.get("taxes")
    if not isinstance(taxes, list):
        return None  # list endpoints don't include the tax split: "not available", not 0
    return sum((_money(t.get("tax_amount")) or Decimal("0.00") for t in taxes
                if kind in str(t.get("tax_name", "")).upper()), Decimal("0.00"))


def map_invoices(invoices: list[dict]) -> dict[str, list]:
    """Zoho invoices (with line_items when fetched in detail) -> {"invoices", "invoice_items", "skipped"}.
    Cost comes from a line's purchase_rate x quantity when Zoho has it; otherwise None."""
    out: dict[str, list] = {"invoices": [], "invoice_items": [], "skipped": []}
    for inv in invoices:
        number, when, total = inv.get("invoice_number"), inv.get("date"), _money(inv.get("total"))
        problems = [p for p, ok in [("no invoice_number", number), ("no date", when),
                                    ("no valid total", total is not None),
                                    ("no customer_id", inv.get("customer_id"))] if not ok]
        if problems:
            out["skipped"].append({"record": number or inv.get("invoice_id") or "?", "reason": "; ".join(problems)})
            continue
        out["invoices"].append({
            "invoice_id": number, "customer_id": inv["customer_id"], "invoice_date": when,
            "status": STATUS_MAP.get(str(inv.get("status", "")).lower(), "Unpaid"), "total_amount": total,
            "cgst_amount": _tax(inv, "CGST"), "sgst_amount": _tax(inv, "SGST"), "igst_amount": _tax(inv, "IGST")})
        for line, item in enumerate(inv.get("line_items") or [], 1):
            revenue = _money(item.get("item_total"))
            if revenue is None:
                out["skipped"].append({"record": f"{number} line {line}", "reason": "no valid item_total"})
                continue
            rate, qty = _money(item.get("purchase_rate")), _money(item.get("quantity"))
            cost = (rate * qty).quantize(Decimal("0.01")) if rate is not None and qty is not None else None
            out["invoice_items"].append({"item_id": f"{number}-{line}", "invoice_id": number,
                                         "item_name": item.get("name"), "revenue": revenue, "cost_amount": cost})
    return out


def map_payments(payments: list[dict], invoice_numbers: dict[str, str] | None = None) -> dict[str, list]:
    """Zoho customer payments -> {"payments", "skipped"}: one row per invoice each payment is applied to.
    invoice_numbers maps Zoho invoice_id -> invoice_number (our invoice_id)."""
    invoice_numbers = invoice_numbers or {}
    out: dict[str, list] = {"payments": [], "skipped": []}
    for pay in payments:
        number, when = pay.get("payment_number") or pay.get("payment_id"), pay.get("date")
        applied = pay.get("invoices") or []
        if not number or not when or not applied:
            out["skipped"].append({"record": number or "?",
                                   "reason": "no number or date" if applied else "not applied to any invoice"})
            continue
        for i, link in enumerate(applied, 1):
            amount = _money(link.get("amount_applied"))
            invoice = invoice_numbers.get(link.get("invoice_id"), link.get("invoice_number"))
            if amount is None or not invoice:
                out["skipped"].append({"record": f"{number}/{i}", "reason": "no invoice or amount_applied"})
                continue
            out["payments"].append({"payment_id": number if len(applied) == 1 else f"{number}-{i}",
                                    "invoice_id": invoice, "payment_date": when, "payment_amount": amount,
                                    "payment_status": "Completed"})
    return out
