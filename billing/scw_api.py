"""Read-only client for the Scaleway Billing API (billing/v2beta1), stdlib only.

All HTTP goes through scw_mcp.http_client (TLS 1.2+, certificate verification,
same-origin redirect protection). The secret key is never logged.

Environment variables on the Scaleway namespace must NOT use the reserved
`SCW_` prefix (platform-rejected), hence BILLING_SECRET_KEY instead of
SCW_SECRET_KEY.
"""

from __future__ import annotations

import base64
import json
import logging
import time
import urllib.error
import urllib.parse
from datetime import date, datetime, timezone

from scw_mcp.http_client import get_with_retry
from scw_mcp.validate import env

_log = logging.getLogger(__name__)

API_BASE = "https://api.scaleway.com/billing/v2beta1"
# Cap for the invoice-CSV export payload (issue #78), aligned with the PDF cap:
# huge inline payloads break the client-side memory limit. Configurable via
# BILLING_MAX_CSV_BYTES.
MAX_CSV_BYTES_DEFAULT = 4 * 1024 * 1024
# ExportInvoices invoice_type values (SDK InvoiceType enum; credit_note added
# per the SDK - the issue text listed only periodic|purchase).
EXPORT_INVOICE_TYPES = ("periodic", "purchase", "credit_note")
# Cap for the invoice-PDF payload (issue #23): huge base64 blobs break the
# client-side sandbox limit; configurable via BILLING_MAX_PDF_BYTES.
MAX_PDF_BYTES_DEFAULT = 4 * 1024 * 1024
CATALOG_BASE = "https://api.scaleway.com/product-catalog/v2alpha1"
# Budgets live in the STABLE billing/v2 API (verified against the official
# scaleway-sdk-python: GET /billing/v2/budgets), NOT in v2beta1 where
# invoices/consumptions live - the 404 in the first deployment came from
# assuming the same version hosts both.
BUDGETS_BASE = "https://api.scaleway.com/billing/v2"
# Observed product-catalog scopes (live test 2026-12-21, issue #51; the
# API is v2alpha1 - values may change). Zonal types return 0 rows for a
# region/global locality without any warning from the API.
ZONAL_PRODUCT_TYPES = frozenset(
    {"instance", "load_balancer", "block_storage", "apple_silicon"}
)
# Issue #51 live feedback: clients naturally try ga/beta/eol - the API wants
# the long forms (SDK enum, 10 values). Map the obvious short forms; unknown
# values pass through unchanged so new enum values keep working.
STATUS_SHORT_FORMS = {
    "ga": "general_availability",
    "beta": "public_beta",
    "eol": "end_of_life",
}
TIMEOUT_S = 15
MAX_PAGE_SIZE = 100
# fetch guards (issue #20): the function runs with a 60s timeout and
# 256 MB; a page loop must never exceed either
FETCH_BUDGET_S = 40.0
MAX_TOTAL_ITEMS = 1000
# Walk-time guard (tail-risk fix): a page fetch in flight cannot be
# interrupted mid-walk. Worst case for ONE page is get_with_retry's two
# attempts (each bounded by TIMEOUT_S) plus the jittered backoff - about
# 2*15s + 1s. The old budget check ran only BETWEEN pages, so a walk
# could still START a page at ~40s elapsed and get killed by the 60s
# platform timeout mid-request (opaque client-side failure instead of a
# readable partial result). New pages are only started while their
# worst-case duration still fits below the hard limit - in practice the
# item cap fires long before, but under pathological backend latency
# the walk now degrades to partial instead of dying at 60s.
PAGE_WORST_S = 2 * TIMEOUT_S + 1.0
FETCH_HARD_LIMIT_S = 55.0


class BillingApiError(RuntimeError):
    """Backend (Scaleway Billing API) error with a readable message.

    status_code carries the upstream HTTP status when one was received
    (None for decode/cap errors with no response) - consumers classify
    by attribute instead of parsing the message text.
    """

    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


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


def _get_json(
    path: str,
    params: dict | None = None,
    base: str = API_BASE,
    auth: bool = True,
) -> dict:
    url = f"{base}{path}"
    if params:
        # doseq=True: list values become REPEATED query params
        # (product_types=a&product_types=b). Issue #51: the catalog API
        # rejects comma-joined multi-values with HTTP 400 ("is not a valid
        # value") - it wants one enum value per repeated parameter.
        # "&" not "?" when the path already carries a query string
        # (external review: never the case today, but no silent
        # breakage if one is ever added)
        sep = "&" if "?" in url else "?"
        url += sep + urllib.parse.urlencode(params, doseq=True)
    try:
        # get_with_retry (scw_mcp >= v1.9): bounded retry for this idempotent
        # GET — a single transient blip (connection error, timeout, HTTP
        # 500/502/503/504) no longer fails a whole multi-page flow; 4xx
        # (incl. 429) raises immediately. Exhausted retries still surface as
        # SourceUnavailable -> 503 + Retry-After below.
        # auth=False (issue #45): public catalog calls omit X-Auth-Token
        # entirely — least exposure; the secret key never leaves the box
        # for endpoints that do not need it.
        body = get_with_retry(url, TIMEOUT_S, headers=_auth_headers() if auth else None)
        return json.loads(body.decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if 500 <= exc.code <= 599:
            # transient backend unavailability -> 503 + Retry-After, not a
            # tool error; the message carries no internal details
            raise SourceUnavailable(
                f"Scaleway Billing API unavailable (HTTP {exc.code}) for {path}"
            ) from None
        if exc.code == 429:
            # issue #49: pass the upstream Retry-After through so the
            # client can plan its backoff instead of guessing. Deliberately
            # NOT retried server-side: scw_mcp.get_with_retry excludes 429
            # by design (consumers own their pacing), and a blind retry
            # inside the 60s function timeout risks losing the whole call.
            retry_after = None
            headers = getattr(exc, "headers", None)
            if headers is not None:
                retry_after = headers.get("Retry-After") or headers.get("retry-after")
            wait = f", retry after {retry_after}s" if retry_after else ""
            raise BillingApiError(
                f"Scaleway API rate limit (HTTP 429) for {path}{wait} - "
                "slow down (sequential calls, small batches) and retry later",
                status_code=429,
            ) from None
        # SAS-10 spirit (external review): the upstream body may carry
        # internal details - the client gets a clean status+path message,
        # the full (truncated) body goes to the server log only.
        body = exc.read().decode("utf-8", "replace")[:300]
        _log.warning("Scaleway Billing API HTTP %s for %s: %s", exc.code, path, body)
        raise BillingApiError(
            f"Scaleway Billing API returned HTTP {exc.code} for {path}",
            status_code=exc.code,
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
    """Parse YYYY-MM-DD or RFC 3339 into a date (time part dropped).

    Delegates to _parse_timestamp (review round 2): a single copy of
    the accepted formats - the third former duplication is gone; the
    UTC normalization comes for free."""
    try:
        return _parse_timestamp(value, label).date()
    except ValueError:
        raise ValueError(
            f"{label} is not a valid date (YYYY-MM-DD or RFC 3339): {value!r}"
        ) from None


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
    base: str = API_BASE,
    auth: bool = True,
    token_paging: bool = False,
) -> dict:
    """Fetch pages until enough rows are collected.

    One page-walk implementation for both pagination styles
    (consolidated from the former _list_all/_list_all_token twins):

    - page-number pagination (token_paging=False, the default): sends
      page=N per request and stops on a short page.
    - token pagination (token_paging=True, e.g. the FinOps /charges
      endpoint): walks page_token/next_page_token, page numbers are not
      part of the protocol; stops when the API sends no next token.

    Stops as soon as `needed` (offset + limit) rows are collected when
    `needed` is given (early stop for tools without local filtering), or
    after the last page otherwise (full scan for local filtering). Two
    guards bound the worst case against the 60s function timeout and
    the 256 MB memory limit:

    - FETCH_BUDGET_S: stop fetching further pages once elapsed; the result
      is marked partial and the handler adds an envelope warning.
    - MAX_TOTAL_ITEMS: hard cap on collected rows per call, same partial
      marking.
    - walk-time guard: a new page is only STARTED while its worst-case
      duration (two retry attempts + backoff, PAGE_WORST_S) still fits
      below FETCH_HARD_LIMIT_S - a page in flight cannot be interrupted,
      so this is what actually bounds the walk to the 60s platform
      timeout (the between-pages budget check alone could not).

    Returns {'items': [...], 'total_count': int, 'partial': bool}.
    total_count is the API's overall total (from the first page that
    provides one), not the number of collected rows; when the API never
    provides it, the number of collected rows is reported (verified at
    build time for the token-paginated endpoints). The limit/offset
    window is applied exactly once by wrap_result in the handler
    (issue #15 lesson).
    """
    collected: list = []
    total_count = None
    partial = False
    page = 1
    page_token = None
    start = time.monotonic()
    while True:
        page_params = {**params, "page_size": MAX_PAGE_SIZE}
        if token_paging:
            if page_token:
                page_params["page_token"] = page_token
        else:
            page_params["page"] = page
        data = _get_json(path, page_params, base=base, auth=auth)
        items = data.get(list_key)
        if not isinstance(items, list):
            raise BillingApiError(
                f"Unexpected API response: missing '{list_key}' list."
            )
        if total_count is None:
            total_count = data.get("total_count")
        collected.extend(items)
        if needed is not None and len(collected) >= needed:
            break
        if token_paging:
            page_token = data.get("next_page_token")
            if not page_token:
                break
        elif len(items) < MAX_PAGE_SIZE:
            break
        if len(collected) >= MAX_TOTAL_ITEMS:
            partial = True
            break
        elapsed = time.monotonic() - start
        # soft budget OR the start guard: never begin a page whose
        # worst-case duration could run past the hard limit
        if elapsed > FETCH_BUDGET_S or elapsed + PAGE_WORST_S > FETCH_HARD_LIMIT_S:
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
    invoice_type: str | None = None,
    offset: int = 0,
    limit: int = 20,
) -> dict:
    """List invoices; returns {'invoices': [...], 'total_count': int, 'partial': bool}.

    Issue #87: WITHOUT date filters the call early-stops at offset+limit
    rows (like every other list tool) - the API's overall total_count is
    reported and no page beyond the window is fetched. The date filters
    are the exception: the Scaleway Billing API ignores
    started_after/started_before, so they are applied LOCALLY on each
    invoice's start_date (inclusive bounds) - local filtering still needs
    the full scan (needed=None; fetch budget and item cap bound it) and
    total_count is the number of FILTERED invoices (only fully meaningful
    on a non-partial fetch). The limit/offset window is applied exactly
    once, by wrap_result in the handler.

    invoice_type (periodic/purchase/credit_note) is applied SERVER-SIDE
    by the API on this endpoint (official Scaleway workaround for the
    credit_note export 400, issue #81 - support confirmed 2026-12-27);
    it does not require a local scan, so early stop applies with it.
    Validated client-side with a readable ValueError, then passed
    through as a query param.

    Queries are unscoped: the IAM key (BillingReadOnly) already restricts
    access to its own organization. Organization/project scoping was removed
    for now to keep the happy path minimal.
    """
    if invoice_type is not None and invoice_type not in EXPORT_INVOICE_TYPES:
        raise ValueError(
            f"invoice_type must be one of {', '.join(EXPORT_INVOICE_TYPES)}, "
            f"got {invoice_type!r}"
        )
    params: dict = {}
    if invoice_type is not None:
        params["invoice_type"] = invoice_type
    local_filter = bool(started_after or started_before)
    data = _list_all(
        "/invoices",
        params,
        "invoices",
        needed=None if local_filter else offset + limit,
    )

    if not local_filter:
        return {
            "invoices": data["items"],
            "total_count": data["total_count"],
            "partial": data["partial"],
        }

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


def readiness_probe() -> dict:
    """One cheap authenticated call for the handler's readiness check:
    proves key validity + API reachability. Public surface for the
    handler (external review) - it has no business calling _get_json.
    Raises SourceUnavailable (backend unreachable) or BillingApiError
    (auth/other API errors) - classification is the caller's job."""
    return _get_json("/discounts", {"page": 1, "page_size": 1})


def get_invoice(invoice_id: str) -> dict:
    """Return a single invoice with details and download URL."""
    return _get_json(f"/invoices/{urllib.parse.quote(invoice_id, safe='')}")


def _b64_content(data: dict, what: str, subject: str) -> tuple[str, bytes]:
    """Content-presence check + strict Base64 decode with readable errors.

    Shared by the two ScwFile consumers (invoice PDF, invoice CSV export):
    both fetch a Base64-encoded payload in JSON and need the same
    defense - missing content and invalid Base64 fail readable instead
    of crashing or passing garbage downstream. Returns the original
    content string (the PDF envelope hands it through unchanged) and the
    decoded bytes.
    """
    content = data.get("content")
    if not isinstance(content, str) or not content:
        raise BillingApiError(
            f"Scaleway Billing API returned no {what} content for {subject}"
        )
    try:
        decoded = base64.b64decode(content, validate=True)
    except ValueError:
        # b64decode raises binascii.Error, a ValueError SUBCLASS (review
        # round 2) - listing it separately was redundant; plain ValueError
        # covers both and keeps programming errors loud
        raise BillingApiError(
            f"Scaleway Billing API returned invalid Base64 for {subject}"
        ) from None
    return content, decoded


def _capped_max_bytes(env_name: str, default: int) -> int:
    """Configurable payload cap with a safe fallback (single source).

    A configured value <= 0 is a MISCONFIGURATION (every fetch would be
    rejected with a confusing cap message, review round 2) - it falls
    back to the default with a warning instead of silently poisoning
    every payload call."""
    try:
        value = int(env(env_name) or default)
    except ValueError:
        return default
    if value <= 0:
        _log.warning(
            "%s=%d is <= 0 - ignoring the misconfiguration, "
            "using the default (%d bytes)",
            env_name,
            value,
            default,
        )
        return default
    return value


def get_invoice_pdf(invoice_id: str) -> dict:
    """Fetch an issued invoice as PDF, Base64-encoded (issue #23).

    Two-step for precise errors: fetch the invoice first - a voided or
    not-yet-issued invoice has NO download_url and gets a clear message
    instead of an opaque 404 from the download endpoint. The download
    operation itself (verified against the SDK: GET
    /billing/v2beta1/invoices/{id}/download) returns JSON with the PDF
    base64-encoded (content/content_type), so it fits _get_json.

    Returns {invoice_id, mime_type, size_bytes, data_base64}. The decoded
    payload must start with %PDF- and stay under BILLING_MAX_PDF_BYTES
    (default 4 MiB) - oversized or malformed payloads fail with a
    readable error instead of breaking the client.
    """
    invoice = _get_json(f"/invoices/{urllib.parse.quote(invoice_id, safe='')}")
    download_url = invoice.get("download_url")
    if not isinstance(download_url, dict) or not (
        download_url.get("invoice_url") or download_url.get("invoice_retry_url")
    ):
        raise BillingApiError(
            f"Invoice {invoice_id} has no PDF available - it is voided or "
            "not issued yet (no download_url). PDFs exist only for issued "
            "invoices."
        )

    data = _get_json(f"/invoices/{urllib.parse.quote(invoice_id, safe='')}/download")
    content_type = data.get("content_type") or "application/pdf"
    content, decoded = _b64_content(data, "PDF", f"invoice {invoice_id}")
    if not decoded.startswith(b"%PDF-"):
        raise BillingApiError(
            f"Scaleway Billing API returned a non-PDF payload for invoice {invoice_id}"
        )

    max_bytes = _capped_max_bytes("BILLING_MAX_PDF_BYTES", MAX_PDF_BYTES_DEFAULT)
    # The cap governs the ENCODED payload that travels as data_base64
    # in the JSON-RPC response (external review: 4 MiB decoded would be
    # ~5.33 MiB on the wire - the platform response limit is 6 MiB)
    if len(content) > max_bytes:
        raise BillingApiError(
            f"Invoice PDF is {len(content)} bytes base64-encoded "
            f"(decoded {len(decoded)}), above the {max_bytes}-byte "
            "cap (BILLING_MAX_PDF_BYTES) - fetch it directly via the "
            "invoice download_url instead"
        )
    return {
        "invoice_id": invoice_id,
        "mime_type": content_type,
        "size_bytes": len(decoded),
        "data_base64": content,
    }


def export_invoices(
    billing_period_start_after: str | None = None,
    billing_period_start_before: str | None = None,
    invoice_type: str | None = None,
) -> dict:
    """Export invoices as CSV, returned inline as text (issue #78).

    The Billing API's ExportInvoices operation (verified against the SDK:
    GET /billing/v2beta1/export-invoices) returns a ScwFile - the CSV
    Base64-encoded in JSON - so it fits _get_json like the invoice PDF
    download. Unlike the CLI (which writes to disk), an MCP server has no
    agent-local filesystem: the CSV is decoded here and handed to the agent
    as data_text for file delivery.

    Filters are pass-through and applied SERVER-SIDE by the API (the export
    endpoint supports them, unlike the plain list endpoint where the date
    filters are applied locally). Dates are validated with the established
    _parse_date and sent as ISO-8601 midnight UTC; boundary semantics are
    the API's ("start date greater than billing_period_start"). invoice_type
    is validated client-side against the SDK's InvoiceType enum minus the
    unknown_type sentinel - a readable ValueError before any API call.

    Returns {mime_type, size_bytes, data_text}. The decoded payload must be
    valid UTF-8 and stay under BILLING_MAX_CSV_BYTES (default 4 MiB) -
    oversized or malformed payloads fail with a readable error.
    """
    if invoice_type is not None and invoice_type not in EXPORT_INVOICE_TYPES:
        raise ValueError(
            f"invoice_type must be one of {', '.join(EXPORT_INVOICE_TYPES)}, "
            f"got {invoice_type!r}"
        )

    params: dict = {"organization_id": _organization_id()}
    if billing_period_start_after is not None:
        after = _parse_date(billing_period_start_after, "billing_period_start_after")
        params["billing_period_start_after"] = f"{after.isoformat()}T00:00:00Z"
    if billing_period_start_before is not None:
        before = _parse_date(billing_period_start_before, "billing_period_start_before")
        params["billing_period_start_before"] = f"{before.isoformat()}T00:00:00Z"
    if invoice_type is not None:
        params["invoice_type"] = invoice_type

    data = _get_json("/export-invoices", params)
    content_type = data.get("content_type") or "text/csv"
    content, decoded = _b64_content(data, "CSV", "the invoice export")
    try:
        text = decoded.decode("utf-8")
    except UnicodeDecodeError:
        raise BillingApiError(
            "Scaleway Billing API returned a non-UTF-8 payload for the invoice export"
        ) from None

    max_bytes = _capped_max_bytes("BILLING_MAX_CSV_BYTES", MAX_CSV_BYTES_DEFAULT)
    # Encoded-length cap, same rationale as the PDF cap above
    if len(content) > max_bytes:
        raise BillingApiError(
            f"Invoice CSV export is {len(content)} bytes base64-encoded "
            f"(decoded {len(decoded)}), above the {max_bytes}-byte cap "
            "(BILLING_MAX_CSV_BYTES) - narrow the export with the date "
            "filters or invoice_type"
        )
    return {
        "mime_type": content_type,
        "size_bytes": len(decoded),
        "data_text": text,
    }


def list_invoice_lines(invoice_id: str, offset: int = 0, limit: int = 20) -> dict:
    """List all lines of a given invoice (issue #79).

    SDK-verified: GET /billing/v2beta1/invoices/{id}/lines - the GetInvoice
    response does NOT embed line items (the Invoice model has no lines
    field), so the dedicated sub-resource is the only source for the
    per-product/per-resource breakdown of an invoice. Standard paginated
    list response (invoice_lines + total_count), fetched via _list_all
    with the usual fetch budget and item cap.
    """
    iid = urllib.parse.quote(invoice_id, safe="")
    return _list_all(
        f"/invoices/{iid}/lines", {}, "invoice_lines", needed=offset + limit
    )


def list_discount_lines(invoice_id: str, offset: int = 0, limit: int = 20) -> dict:
    """List the discount lines of a given invoice (issue #79).

    SDK-verified: GET /billing/v2beta1/invoices/{id}/discount-lines - shows
    where credits were applied on that specific invoice (as opposed to
    list_discounts, which lists the current voucher/free-tier balances
    across the organization). Same _list_all envelope as the lines tool.
    """
    iid = urllib.parse.quote(invoice_id, safe="")
    return _list_all(
        f"/invoices/{iid}/discount-lines", {}, "discount_lines", needed=offset + limit
    )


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


def _parse_timestamp(value: str, label: str) -> datetime:
    """Parse YYYY-MM-DD or RFC 3339 into a UTC datetime (for comparisons)."""
    for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S%z"):
        try:
            parsed = datetime.strptime(value, fmt)
        except ValueError:
            continue
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
        return parsed
    # ValueError, not BillingApiError (review round 2): client-supplied
    # input, same class as every other input validation
    raise ValueError(
        f"{label} is not a valid timestamp (YYYY-MM-DD or RFC 3339): {value!r}"
    )


def list_catalog_prices(
    product_types: list[str] | None = None,
    status: list[str] | str | None = None,
    region: str | None = None,
    zone: str | None = None,
    datacenter: str | None = None,
    global_catalog: bool | None = None,
    offset: int = 0,
    limit: int = 20,
) -> dict:
    """List catalog retail prices (issue #45, Product Catalog public API).

    Answers "what would X cost?" — gross list prices per SKU/product
    with locality and unit of measure; no authentication (the endpoint
    is public), so the call omits X-Auth-Token entirely.

    Exactly ONE locality must be set: global_catalog (bool), region,
    zone or datacenter — validated client-side with a readable error
    instead of an API 400. product_types filters by product family
    (instance, object_storage, serverless_functions, ...), status by
    lifecycle (e.g. ga / beta / eol).

    API is v2alpha1 (alpha): the raw dicts are passed through as-is, so
    unknown or renamed fields never break the tool; only the products
    list and total_count are extracted. Catalog SKUs and billing SKUs
    are NOT guaranteed to match 1:1 — the client joins on identifiers;
    retail prices are gross list prices, free-tier credits and
    discounts are not included (those live in the billing tools).
    """
    # global_catalog=False is an explicit "not global" - it counts as
    # UNSET for the exactly-one-locality rule (false + region is a valid
    # choice), while global_catalog=True selects the global catalog
    locality = [
        ("global", global_catalog is True),
        ("region", region is not None),
        ("zone", zone is not None),
        ("datacenter", datacenter is not None),
    ]
    set_count = sum(1 for _, is_set in locality if is_set)
    if set_count != 1:
        raise ValueError(
            "exactly one locality is required: global_catalog, region, "
            "zone or datacenter"
        )

    params: dict = {}
    if global_catalog is not None:
        params["global"] = "true" if global_catalog else "false"
    if region:
        params["region"] = region
    if zone:
        params["zone"] = zone
    if datacenter:
        params["datacenter"] = datacenter
    if product_types:
        # list value -> repeated query params via urlencode(doseq=True);
        # a comma join is rejected by the API as one invalid enum value (#51)
        params["product_types"] = product_types
    if status:
        if isinstance(status, str):
            status = [status]
        # repeated query params (like product_types); short forms mapped
        params["status"] = [STATUS_SHORT_FORMS.get(v, v) for v in status]

    result = _list_all(
        "/public-catalog/products",
        params,
        "products",
        needed=offset + limit,
        base=CATALOG_BASE,
        auth=False,
    )

    # issue #51: zonal product_types silently return 0 rows for a
    # region/global locality - surface that as an envelope hint instead
    # of letting the client debug an empty result
    hints: list = []
    if not result["items"] and product_types:
        locality_is_region_or_global = region is not None or global_catalog is not None
        zonal_requested = set(product_types) & ZONAL_PRODUCT_TYPES
        if locality_is_region_or_global and zonal_requested:
            hints.append(
                "zonal product_types ("
                + ", ".join(sorted(zonal_requested))
                + ") return 0 rows for a region/global locality - retry "
                "with a zone or datacenter locality (e.g. zone: fr-par-1)"
            )
    if hints:
        result["hints"] = hints
    return result


def list_budgets(offset: int = 0, limit: int = 20) -> dict:
    """List billing budgets (issue #44).

    A budget caps the consumption of a scope (organization/project) per
    month; alerts notify when thresholds are crossed. Read-only: creating
    or changing budgets is a console action, deliberately out of scope.

    Verified against the official scaleway-sdk-python: budgets live in
    the STABLE billing/v2 API (GET /billing/v2/budgets), and the Budget
    object INLINES its alerts - there is no separate list-alerts
    endpoint at all. So the API does the nesting for us; use
    list_budget_alerts for the flattened view.

    Returns {'items', 'total_count', 'partial'} with early stop at
    offset+limit.
    """
    return _list_all(
        "/budgets",
        {"organization_id": _organization_id()},
        "budgets",
        needed=offset + limit,
        base=BUDGETS_BASE,
    )


def list_budget_alerts(budget_id: str | None = None) -> dict:
    """List budget alerts, flattened client-side (issue #44).

    The billing/v2 API has NO list-endpoint for alerts - alerts are
    inlined in each Budget object. This flattens them: fetch budgets
    (full scan, bounded by the usual fetch guards; budgets are few),
    then project every alert into a flat row carrying budget_id and
    budget_name for the join back to list_budgets.

    budget_id (optional) restricts the flattening to that budget.
    Returns ALL flattened rows; the limit/offset window is applied
    exactly once, by wrap_result in the handler (the consumer-wide
    invariant - a former second slice here shifted the window twice
    and returned alerts[offset*2 : ...]).

    Deliberately NO early exit (review round 2): _list_all's needed
    counts BUDGET rows, not flattened alerts - wiring it through would
    stop the scan after a page of alert-less budgets while later
    budgets still hold the wanted rows. The full walk stays (budgets
    are few; the fetch guards bound it).
    """
    data = _list_all(
        "/budgets",
        {"organization_id": _organization_id()},
        "budgets",
        base=BUDGETS_BASE,
    )
    alerts: list = []
    for budget in data["items"]:
        if not isinstance(budget, dict):
            continue
        if budget_id and budget.get("id") != budget_id:
            continue
        for alert in budget.get("alerts") or []:
            if not isinstance(alert, dict):
                continue
            row = dict(alert)
            row.setdefault("budget_id", budget.get("id"))
            row["budget_name"] = budget.get("name")
            alerts.append(row)
    return {
        "items": alerts,
        "total_count": len(alerts),
        "partial": data["partial"],
    }


def list_charges(
    start_date_after: str | None = None,
    end_date_before: str | None = None,
    resource_ids: list[str] | None = None,
    skus: list[str] | None = None,
    invoice_ids: list[str] | None = None,
    clamp_to_time_range: bool | None = None,
    offset: int = 0,
    limit: int = 20,
) -> dict:
    """List raw consumption charges (FinOps API, issue #22).

    Per-resource attribution with arbitrary time windows - the
    invoice-oriented consumption tools cannot provide this. Dates accept
    YYYY-MM-DD or RFC 3339 (both inclusive bounds, date-only normalizes to
    midnight UTC); start must be <= end. clamp_to_time_range=True slices
    charges exactly to the window (partial charges for overlapping usage);
    False (the API default) returns only charges fully inside the window.

    The organization comes from BILLING_ORGANIZATION_ID (server-side env),
    never from the client - the endpoint mandates organization_ids or
    project_ids and we keep the least-exposure pattern of the other tools.

    Query keys follow the official SDK (billing/v2beta1 ListCharges):
    snake_case, filters repeated per value - `start_date_after`,
    `end_date_before`, `resource_ids`, `skus`, `invoice_ids`,
    `clamp_to_time_range` (issues #103 and the same-key cluster: the
    old camelCase/comma-joined forms were silently ignored by the
    backend). Because a server-side filter that may be ignored cannot
    be the contract, skus/resource_ids/invoice_ids results are
    additionally filtered LOCALLY by each charge's sku/resource_id/
    invoice_id - with any of them set the call walks the full result
    (needed=None; fetch guards bound it) and total_count is the number
    of FILTERED charges, like the date-filtered list_invoices case.
    Date windows are NOT locally re-filtered (their windowing/clamp
    semantics belong to the server; the key fix restores them).

    Note: FinOps data is calculated differently from consumption data
    (rounding/aggregation), so small discrepancies between both sources
    are expected. resource_name is only populated if the product enabled
    the backend transfer when creating the resource.
    """
    params: dict = {"organization_id": _organization_id()}

    after = (
        _parse_timestamp(start_date_after, "start_date_after")
        if start_date_after
        else None
    )
    before = (
        _parse_timestamp(end_date_before, "end_date_before")
        if end_date_before
        else None
    )
    if after is not None and before is not None and after > before:
        raise ValueError("start_date_after must be <= end_date_before")
    if after is not None:
        # Issue #84: send the PARSED value as RFC 3339 UTC, not the raw
        # input string - the FinOps API rejects date-only values with a
        # confusing HTTP 400 (its parser requires the full timestamp).
        # _parse_timestamp already normalizes offset inputs to UTC, so
        # strftime yields the correct instant; date-only input becomes
        # the documented midnight-UTC.
        params["start_date_after"] = after.strftime("%Y-%m-%dT%H:%M:%SZ")
    if before is not None:
        params["end_date_before"] = before.strftime("%Y-%m-%dT%H:%M:%SZ")
    if resource_ids:
        params["resource_ids"] = list(resource_ids)
    if skus:
        params["skus"] = list(skus)
    if invoice_ids:
        params["invoice_ids"] = list(invoice_ids)
    if clamp_to_time_range is not None:
        params["clamp_to_time_range"] = "true" if clamp_to_time_range else "false"

    untrusted = bool(skus or resource_ids or invoice_ids)
    data = _list_all(
        "/charges",
        params,
        "charges",
        needed=None if untrusted else offset + limit,
        token_paging=True,
    )
    if untrusted:
        # Guarantee the filter contract even if an upstream deployment still
        # ignores the query parameters: never return unmatched rows.
        wanted_skus = set(skus or [])
        wanted_resources = set(resource_ids or [])
        wanted_invoices = set(invoice_ids or [])
        items = [
            charge
            for charge in data["items"]
            if isinstance(charge, dict)
            and (not wanted_skus or charge.get("sku") in wanted_skus)
            and (not wanted_resources or charge.get("resource_id") in wanted_resources)
            and (not wanted_invoices or charge.get("invoice_id") in wanted_invoices)
        ]
        return {"items": items, "total_count": len(items), "partial": data["partial"]}
    return data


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
