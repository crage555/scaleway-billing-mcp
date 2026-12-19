"""Read-only client for the Scaleway Billing API (billing/v2beta1), stdlib only.

All HTTP goes through scw_mcp.http (TLS 1.2+, certificate verification,
same-origin redirect protection). The secret key is never logged.

Environment variables on the Scaleway namespace must NOT use the reserved
`SCW_` prefix (platform-rejected), hence BILLING_SECRET_KEY instead of
SCW_SECRET_KEY.
"""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.parse
from datetime import date, datetime

from scw_mcp.http import get_with_retry
from scw_mcp.validate import env

_log = logging.getLogger(__name__)

API_BASE = "https://api.scaleway.com/billing/v2beta1"
TIMEOUT_S = 15
MAX_PAGE_SIZE = 100
# fetch guards (issue #20): the function runs with a 60s timeout and
# 256 MB; a page loop must never exceed either
FETCH_BUDGET_S = 40.0
MAX_TOTAL_ITEMS = 1000


class BillingApiError(RuntimeError):
    """Backend (Scaleway Billing API) error with a readable message."""


class SourceUnavailable(OSError):
    """Backend unreachable or answered 5xx - the gateway maps this to
    HTTP 503 + Retry-After (unavailable_exceptions), so clients know to
    retry later instead of treating it as a tool failure."""


def _auth_headers() -> dict:
    secret_key = env("BILLING_SECRET_KEY")
    if not secret_key:
        raise BillingApiError(
            "BILLING_SECRET_KEY is not set on the namespace - configure it as a "
            "Scaleway secret (IAM application key with BillingReadOnly). "
            "Note: env names with the SCW_ prefix are reserved by Scaleway "
            "and cannot be set on a namespace."
        )
    return {"X-Auth-Token": secret_key}


def _get_json(path: str, params: dict | None = None) -> dict:
    url = f"{API_BASE}{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    try:
        # get_with_retry (scw_mcp >= v1.9): bounded retry for this idempotent
        # GET — a single transient blip (connection error, timeout, HTTP
        # 500/502/503/504) no longer fails a whole multi-page flow; 4xx
        # (incl. 429) raises immediately. Exhausted retries still surface as
        # SourceUnavailable -> 503 + Retry-After below.
        body = get_with_retry(url, TIMEOUT_S, headers=_auth_headers())
        return json.loads(body.decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if 500 <= exc.code <= 599:
            # transient backend unavailability -> 503 + Retry-After, not a
            # tool error; the message carries no internal details
            raise SourceUnavailable(
                f"Scaleway Billing API unavailable (HTTP {exc.code}) for {path}"
            ) from None
        body = exc.read().decode("utf-8", "replace")[:300]
        raise BillingApiError(
            f"Scaleway Billing API returned HTTP {exc.code} for {path}: {body}"
        ) from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise SourceUnavailable(
            f"Scaleway Billing API unreachable for {path}"
        ) from None
    except json.JSONDecodeError:
        raise BillingApiError(
            f"Scaleway Billing API returned invalid JSON for {path}"
        ) from None


def _parse_date(value: str, label: str) -> date:
    """Parse YYYY-MM-DD or RFC 3339 into a date (time part dropped)."""
    for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S%z"):
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            continue
    raise BillingApiError(
        f"{label} is not a valid date (YYYY-MM-DD or RFC 3339): {value!r}"
    )


def _invoice_start_date(invoice: dict, invoice_id: str) -> date:
    value = invoice.get("start_date")
    if not isinstance(value, str) or not value.strip():
        raise BillingApiError(
            f"Invoice {invoice_id} has no parseable start_date; "
            "cannot apply the date filter."
        )
    return _parse_date(value, "start_date")


def _list_all(
    path: str,
    params: dict,
    list_key: str,
    needed: int | None = None,
) -> dict:
    """Fetch pages until enough rows are collected.

    Stops as soon as `needed` (offset + limit) rows are collected when
    `needed` is given (early stop for tools without local filtering), or
    after the last page otherwise (full scan for local filtering). Two
    guards bound the worst case against the 60s function timeout and the
    256 MB memory limit:

    - FETCH_BUDGET_S: stop fetching further pages once elapsed; the result
      is marked partial and the handler adds an envelope warning.
    - MAX_TOTAL_ITEMS: hard cap on collected rows per call, same partial
      marking.

    Returns {'items': [...], 'total_count': int, 'partial': bool}.
    total_count is the API's overall total (from the first page), not the
    number of collected rows; the limit/offset window is applied exactly
    once by wrap_result in the handler (issue #15 lesson).
    """
    collected: list = []
    total_count = None
    partial = False
    page = 1
    start = time.monotonic()
    while True:
        data = _get_json(path, {**params, "page": page, "page_size": MAX_PAGE_SIZE})
        items = data.get(list_key)
        if not isinstance(items, list):
            raise BillingApiError(
                f"Unexpected Billing API response: missing '{list_key}' list."
            )
        if total_count is None:
            total_count = data.get("total_count", len(items))
        collected.extend(items)
        if needed is not None and len(collected) >= needed:
            break
        if len(items) < MAX_PAGE_SIZE:
            break
        if len(collected) >= MAX_TOTAL_ITEMS:
            partial = True
            break
        if time.monotonic() - start > FETCH_BUDGET_S:
            partial = True
            break
        page += 1
    return {
        "items": collected,
        "total_count": total_count if total_count is not None else len(collected),
        "partial": partial,
    }


def list_invoices(
    started_after: str | None = None,
    started_before: str | None = None,
) -> dict:
    """List invoices; returns {'invoices': [...], 'total_count': int, 'partial': bool}.

    The Scaleway Billing API ignores started_after/started_before, so the
    date filters are applied LOCALLY on each invoice's start_date
    (inclusive bounds). Local filtering needs the full scan (needed=None);
    the fetch budget and item cap bound it. total_count is the number of
    FILTERED invoices (only fully meaningful on a non-partial fetch); the
    limit/offset window is applied exactly once, by wrap_result in the
    handler.

    Queries are unscoped: the IAM key (BillingReadOnly) already restricts
    access to its own organization. Organization/project scoping was removed
    for now to keep the happy path minimal.
    """
    data = _list_all("/invoices", {}, "invoices")
    collected = data["items"]

    after = _parse_date(started_after, "started_after") if started_after else None
    before = _parse_date(started_before, "started_before") if started_before else None

    filtered: list = []
    for invoice in collected:
        if after is not None or before is not None:
            invoice_id = invoice.get("id") if isinstance(invoice, dict) else None
            start = _invoice_start_date(invoice, invoice_id)
            if after is not None and start < after:
                continue
            if before is not None and start > before:
                continue
        filtered.append(invoice)

    return {
        "invoices": filtered,
        "total_count": len(filtered),
        "partial": data["partial"],
    }


def get_invoice(invoice_id: str) -> dict:
    """Return a single invoice with details and download URL."""
    return _get_json(f"/invoices/{urllib.parse.quote(invoice_id, safe='')}")


def _organization_id() -> str:
    organization_id = env("BILLING_ORGANIZATION_ID")
    if not organization_id:
        raise BillingApiError(
            "BILLING_ORGANIZATION_ID is not set on the namespace - configure it "
            "as a Scaleway secret (your Organization UUID, Console -> "
            "Organization settings). The consumption and tax endpoints "
            "require it (one of organization_id/project_id must be set)."
        )
    return organization_id


def list_consumptions(
    billing_period: str | None = None, offset: int = 0, limit: int = 20
) -> dict:
    """List consumptions; returns {'items', 'total_count', 'partial'}.

    Day-current spend for the given billing period. billing_period is
    YYYY-MM; None/empty -> the API defaults to the current period.
    No local filtering -> early stop once offset+limit rows are fetched;
    total_count is the API's overall total for the period.
    """
    params = {"organization_id": _organization_id()}
    if billing_period:
        params["billing_period"] = billing_period
    return _list_all("/consumptions", params, "consumptions", needed=offset + limit)


def list_discounts(offset: int = 0, limit: int = 20) -> dict:
    """List discounts; returns {'items', 'total_count', 'partial'}.

    Discounts are not period-scoped (the endpoint has no billing_period
    parameter); rows carry mode/value_used/value_remaining balances.
    Early stop once offset+limit rows are fetched; total_count is the
    API's overall total.
    """
    return _list_all("/discounts", {}, "discounts", needed=offset + limit)


def list_taxes(
    billing_period: str | None = None, offset: int = 0, limit: int = 20
) -> dict:
    """List consumption taxes; returns {'items', 'total_count', 'partial'}.

    billing_period is YYYY-MM; None/empty -> the API defaults to the
    current period. Early stop once offset+limit rows are fetched;
    total_count is the API's overall total for the period.
    """
    params = {"organization_id": _organization_id()}
    if billing_period:
        params["billing_period"] = billing_period
    return _list_all("/taxes", params, "taxes", needed=offset + limit)
