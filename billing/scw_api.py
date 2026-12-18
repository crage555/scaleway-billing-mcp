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


def list_invoices(
    limit: int = 20,
    offset: int = 0,
    started_after: str | None = None,
    started_before: str | None = None,
) -> dict:
    """List invoices; returns {'invoices': [...], 'total_count': int}.

    Fetches API pages (100 per page, newest first) until the requested
    offset+limit window is filled, then slices locally.

    Queries are unscoped: the IAM key (BillingReadOnly) already restricts
    access to its own organization. Organization/project scoping was removed
    for now to keep the happy path minimal.
    """
    params = {}
    if started_after:
        params["started_after"] = started_after
    if started_before:
        params["started_before"] = started_before

    collected: list = []
    total_count = None
    page = 1
    while len(collected) < offset + limit:
        data = _get_json(
            "/invoices", {**params, "page": page, "page_size": MAX_PAGE_SIZE}
        )
        invoices = data.get("invoices")
        if not isinstance(invoices, list):
            raise BillingApiError(
                "Unexpected Billing API response: missing 'invoices' list."
            )
        if total_count is None:
            total_count = data.get("total_count", len(invoices))
        collected.extend(invoices)
        if len(invoices) < MAX_PAGE_SIZE:
            break
        page += 1

    return {
        "invoices": collected[offset : offset + limit],
        "total_count": total_count if total_count is not None else len(collected),
    }


def get_invoice(invoice_id: str) -> dict:
    """Return a single invoice with details and download URL."""
    return _get_json(f"/invoices/{urllib.parse.quote(invoice_id, safe='')}")
