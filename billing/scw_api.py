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
import urllib.error
import urllib.parse
from datetime import date, datetime

from scw_mcp.http import http_open
from scw_mcp.validate import env

_log = logging.getLogger(__name__)

API_BASE = "https://api.scaleway.com/billing/v2beta1"
TIMEOUT_S = 15
MAX_PAGE_SIZE = 100


class BillingApiError(RuntimeError):
    """Backend (Scaleway Billing API) error with a readable message."""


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
        with http_open(url, TIMEOUT_S, headers=_auth_headers()) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")[:300]
        raise BillingApiError(
            f"Scaleway Billing API returned HTTP {exc.code} for {path}: {body}"
        ) from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise BillingApiError(
            f"Scaleway Billing API unreachable for {path}: {exc}"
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


def list_invoices(
    started_after: str | None = None,
    started_before: str | None = None,
) -> dict:
    """List invoices; returns {'invoices': [...], 'total_count': int}.

    The Scaleway Billing API ignores started_after/started_before, so the
    date filters are applied LOCALLY on each invoice's start_date
    (inclusive bounds). All pages are fetched (100 per page, newest first),
    filtered, and the full filtered list is returned; the limit/offset
    window is applied exactly once, by wrap_result in the handler.

    Queries are unscoped: the IAM key (BillingReadOnly) already restricts
    access to its own organization. Organization/project scoping was removed
    for now to keep the happy path minimal.
    """
    collected: list = []
    page = 1
    while True:
        data = _get_json("/invoices", {"page": page, "page_size": MAX_PAGE_SIZE})
        invoices = data.get("invoices")
        if not isinstance(invoices, list):
            raise BillingApiError(
                "Unexpected Billing API response: missing 'invoices' list."
            )
        collected.extend(invoices)
        if len(invoices) < MAX_PAGE_SIZE:
            break
        page += 1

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

    return {"invoices": filtered, "total_count": len(filtered)}


def get_invoice(invoice_id: str) -> dict:
    """Return a single invoice with details and download URL."""
    return _get_json(f"/invoices/{urllib.parse.quote(invoice_id, safe='')}")
