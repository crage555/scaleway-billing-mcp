"""Scaleway Billing MCP server — entrypoint for the Serverless Function.

Wires the 13 read-only billing tools (list_invoices, get_invoice,
get_invoice_pdf, export_invoices, list_invoice_lines, list_discount_lines,
list_consumption, list_discounts, list_taxes, list_charges, list_budgets,
list_budget_alerts, list_catalog_prices) into the hardened scw_mcp
gateway (JSON-RPC over HTTP POST, Bearer auth, rate limits).
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone

from scw_mcp import lazy_handle
from scw_mcp.auth import load_token
from scw_mcp.cache import cached_readiness
from scw_mcp.validate import wrap_result

from billing import scw_api
from billing.tools import TOOLS

VERSION = "1.3.0-rc1"
SERVER_NAME = "scaleway-billing-mcp"
READINESS_TTL_S_DEFAULT = 120

logging.basicConfig(level=logging.INFO)


def call_tool(name: str, arguments: dict, event) -> str | dict | None:
    """Dispatch a tools/call to the billing backend (read-only)."""
    if name == "list_invoices":
        limit, offset = _validated_paging(arguments)
        started_after = _validated_date(arguments, "started_after")
        started_before = _validated_date(arguments, "started_before")
        invoice_type = arguments.get("invoice_type")
        if invoice_type is not None and (
            not isinstance(invoice_type, str) or not invoice_type.strip()
        ):
            raise ValueError("invoice_type must be a non-empty string when given")
        data = scw_api.list_invoices(
            started_after=started_after,
            started_before=started_before,
            invoice_type=(invoice_type.strip() if invoice_type else None),
            offset=offset,
            limit=limit,
        )
        filters = {"limit": limit, "offset": offset}
        if started_after:
            filters["started_after"] = started_after
        if started_before:
            filters["started_before"] = started_before
        if invoice_type:
            filters["invoice_type"] = invoice_type.strip()
        # scw_api returns the FULL (date-filtered) list; the limit/offset
        # window is applied exactly once here, by wrap_result.
        return wrap_result(
            data["invoices"],
            limit,
            warnings=_partial_warning(data),
            meta=filters,
            offset=offset,
            total=data["total_count"],
        )
    if name == "get_invoice":
        invoice = scw_api.get_invoice(_validated_invoice_id(arguments))
        # compact like wrap_result (external review): the envelope
        # travels as MCP text content - indentation is pure token
        # overhead and inflates large payloads (PDF base64!)
        return json.dumps(invoice, ensure_ascii=False)
    if name == "get_invoice_pdf":
        pdf = scw_api.get_invoice_pdf(_validated_invoice_id(arguments))
        return json.dumps(pdf, ensure_ascii=False)
    if name == "export_invoices":
        start_after = arguments.get("billing_period_start_after")
        start_before = arguments.get("billing_period_start_before")
        invoice_type = arguments.get("invoice_type")
        for label, value in (
            ("billing_period_start_after", start_after),
            ("billing_period_start_before", start_before),
            ("invoice_type", invoice_type),
        ):
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise ValueError(f"{label} must be a non-empty string when given")
        csv = scw_api.export_invoices(
            billing_period_start_after=(start_after or None),
            billing_period_start_before=(start_before or None),
            invoice_type=(invoice_type.strip() if invoice_type else None),
        )
        return json.dumps(csv, ensure_ascii=False)
    if name in ("list_invoice_lines", "list_discount_lines"):
        # both tools differ only in the backend function (issue #79 twins)
        invoice_id = _validated_invoice_id(arguments)
        limit, offset = _validated_paging(arguments)
        fetch = (
            scw_api.list_invoice_lines
            if name == "list_invoice_lines"
            else scw_api.list_discount_lines
        )
        data = fetch(invoice_id, offset=offset, limit=limit)
        return wrap_result(
            data["items"],
            limit,
            warnings=_partial_warning(data),
            meta={"invoice_id": invoice_id, "limit": limit, "offset": offset},
            offset=offset,
            total=data["total_count"],
        )
    if name == "list_consumption":
        limit, offset = _validated_paging(arguments)
        billing_period = _validated_billing_period(arguments)
        data = scw_api.list_consumptions(billing_period, offset=offset, limit=limit)
        filters = {"limit": limit, "offset": offset}
        if billing_period:
            filters["billing_period"] = billing_period
        return wrap_result(
            data["items"],
            limit,
            warnings=_partial_warning(data),
            meta=filters,
            offset=offset,
            total=data["total_count"],
        )
    if name == "list_discounts":
        limit, offset = _validated_paging(arguments)
        data = scw_api.list_discounts(offset=offset, limit=limit)
        filters = {"limit": limit, "offset": offset}
        return wrap_result(
            data["items"],
            limit,
            warnings=_partial_warning(data),
            meta=filters,
            offset=offset,
            total=data["total_count"],
        )
    if name == "list_taxes":
        limit, offset = _validated_paging(arguments)
        billing_period = _validated_billing_period(arguments)
        data = scw_api.list_taxes(billing_period, offset=offset, limit=limit)
        filters = {"limit": limit, "offset": offset}
        if billing_period:
            filters["billing_period"] = billing_period
        return wrap_result(
            data["items"],
            limit,
            warnings=_partial_warning(data),
            meta=filters,
            offset=offset,
            total=data["total_count"],
        )
    if name == "list_charges":
        limit, offset = _validated_paging(arguments)
        start = _validated_date(arguments, "start_date_after")
        end = _validated_date(arguments, "end_date_before")
        resource_ids = _validated_string_list(arguments, "resource_ids")
        skus = _validated_string_list(arguments, "skus")
        invoice_ids = _validated_string_list(arguments, "invoice_ids")
        clamp = _validated_bool(arguments, "clamp_to_time_range")
        data = scw_api.list_charges(
            start_date_after=start,
            end_date_before=end,
            resource_ids=resource_ids,
            skus=skus,
            invoice_ids=invoice_ids,
            clamp_to_time_range=clamp,
            offset=offset,
            limit=limit,
        )
        filters = {"limit": limit, "offset": offset}
        if start:
            filters["start_date_after"] = start
        if end:
            filters["end_date_before"] = end
        if resource_ids:
            filters["resource_ids"] = resource_ids
        if skus:
            filters["skus"] = skus
        if invoice_ids:
            filters["invoice_ids"] = invoice_ids
        if clamp is not None:
            filters["clamp_to_time_range"] = clamp
        return wrap_result(
            data["items"],
            limit,
            warnings=_partial_warning(data),
            meta=filters,
            offset=offset,
            total=data["total_count"],
        )
    if name == "list_budgets":
        limit, offset = _validated_paging(arguments)
        data = scw_api.list_budgets(offset=offset, limit=limit)
        return wrap_result(
            data["items"],
            limit,
            warnings=_partial_warning(data),
            meta={"limit": limit, "offset": offset},
            offset=offset,
            total=data["total_count"],
        )
    if name == "list_budget_alerts":
        limit, offset = _validated_paging(arguments)
        budget_id = arguments.get("budget_id")
        if budget_id is not None and (
            not isinstance(budget_id, str) or not budget_id.strip()
        ):
            raise ValueError("budget_id must be a non-empty string")
        data = scw_api.list_budget_alerts(
            budget_id=budget_id.strip() if budget_id else None,
        )
        filters = {"limit": limit, "offset": offset}
        if budget_id:
            filters["budget_id"] = budget_id.strip()
        return wrap_result(
            data["items"],
            limit,
            warnings=_partial_warning(data),
            meta=filters,
            offset=offset,
            total=data["total_count"],
        )
    if name == "list_catalog_prices":
        limit, offset = _validated_paging(arguments)
        global_catalog = _validated_bool(arguments, "global_catalog")
        region = _validated_opt_string(arguments, "region")
        zone = _validated_opt_string(arguments, "zone")
        datacenter = _validated_opt_string(arguments, "datacenter")
        product_types = _validated_string_list(arguments, "product_types")
        status_value = arguments.get("status")
        if status_value is None or status_value == "":
            status = None
        elif isinstance(status_value, str):
            status = [status_value.strip()]
        elif isinstance(status_value, list) and all(
            isinstance(item, str) and item.strip() for item in status_value
        ):
            # Review round 5: strip like the string case and like
            # _validated_string_list - " ga " used to travel to the API
            # unstripped and die with HTTP 400. [] is a client mistake,
            # not "no filter" (the same deliberate semantics as
            # product_types): all() over an empty list used to pass and
            # silently drop the filter.
            status = [item.strip() for item in status_value]
            if not status:
                raise ValueError("status must be a non-empty list when given")
        else:
            raise ValueError("status must be a string or a list of non-empty strings")
        data = scw_api.list_catalog_prices(
            product_types=product_types,
            status=status,
            region=region,
            zone=zone,
            datacenter=datacenter,
            global_catalog=global_catalog,
            offset=offset,
            limit=limit,
        )
        filters = {"limit": limit, "offset": offset}
        if global_catalog is not None:
            filters["global_catalog"] = global_catalog
        if region:
            filters["region"] = region
        if zone:
            filters["zone"] = zone
        if datacenter:
            filters["datacenter"] = datacenter
        if product_types:
            filters["product_types"] = product_types
        if status:
            filters["status"] = status
        return wrap_result(
            data["items"],
            limit,
            warnings=(_partial_warning(data) or []) + (data.get("hints") or []),
            meta=filters,
            offset=offset,
            total=data["total_count"],
        )
    raise RuntimeError(f"Unknown tool: {name}")


def _partial_warning(data: dict) -> list | None:
    """Envelope warning when the fetch budget or item cap cut the scan short.

    The limits come from the scw_api guards (single source of truth) so the
    message cannot drift from the enforced values.
    """
    if data.get("partial"):
        return [
            "partial result: item cap "
            f"({scw_api.MAX_TOTAL_ITEMS}), fetch budget "
            f"({scw_api.FETCH_BUDGET_S:g}s) or walk-time guard "
            "(starting another page could risk the function timeout) "
            "reached - the response may be incomplete; narrow the window "
            "or page further"
        ]
    return None


def _validated_billing_period(arguments: dict) -> str | None:
    value = arguments.get("billing_period")
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise ValueError("billing_period must be a string (YYYY-MM)")
    value = value.strip()
    if not value:
        return None
    try:
        parsed = datetime.strptime(value, "%Y-%m")
    except ValueError:
        raise ValueError("billing_period must be YYYY-MM (e.g. 2026-12)") from None
    if parsed.strftime("%Y-%m") != value:
        raise ValueError("billing_period must be YYYY-MM (e.g. 2026-12)")
    if parsed > datetime.now(timezone.utc).replace(day=1, tzinfo=None):
        raise ValueError("billing_period must not be in the future")
    return value


def _validated_invoice_id(arguments: dict) -> str:
    invoice_id = arguments.get("invoice_id")
    if not isinstance(invoice_id, str) or not invoice_id.strip():
        raise ValueError("invoice_id must be a non-empty string")
    return invoice_id.strip()


def _validated_paging(arguments: dict) -> tuple[int, int]:
    limit = arguments.get("limit", 20)
    offset = arguments.get("offset", 0)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError("limit must be an integer between 1 and 100")
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ValueError("offset must be a non-negative integer")
    return limit, offset


def _validated_date(arguments: dict, key: str) -> str | None:
    value = arguments.get(key)
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise ValueError(f"{key} must be a string (YYYY-MM-DD or RFC 3339)")
    value = value.strip()
    if not value:
        return None
    if not _is_plausible_date(value):
        raise ValueError(f"{key} must be YYYY-MM-DD or an RFC 3339 timestamp")
    return value


def _validated_string_list(arguments: dict, key: str) -> list[str] | None:
    value = arguments.get(key)
    if value is None:
        return None
    if not isinstance(value, list) or not all(
        isinstance(item, str) and item.strip() for item in value
    ):
        raise ValueError(f"{key} must be a list of non-empty strings")
    stripped = [item.strip() for item in value]
    if not stripped:
        # [] is a client mistake, not "no filter" (review round 2):
        # silent unfiltered results are the worst outcome for an LLM
        raise ValueError(f"{key} must be a non-empty list when given")
    return stripped


def _validated_opt_string(arguments: dict, key: str) -> str | None:
    value = arguments.get(key)
    if value is None or value == "":
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} must be a non-empty string")
    return value.strip()


def _validated_bool(arguments: dict, key: str) -> bool | None:
    value = arguments.get(key)
    if value is None:
        return None
    if not isinstance(value, bool):
        raise ValueError(f"{key} must be a boolean")
    return value


def _is_plausible_date(value: str) -> bool:
    for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S%z"):
        try:
            datetime.strptime(value, fmt)
        except ValueError:
            continue
        return True
    return False


def _readiness() -> dict:
    """Deepened /health readiness (issue #74): env-presence first, then a
    cached authenticated probe.

    Two tiers, deliberately different in cost and freshness:

    1. Env presence (uncached, zero I/O, always current): a missing secret
       is misconfiguration - /health reports ready:false + HTTP 503 with
       missing_secrets so post-deploy smoke checks catch it before the
       first real tool call does.
    2. Credential + backend probe (cached): with secrets present, one cheap
       authenticated call (discounts, page_size=1) proves the key is valid
       and the Billing API is reachable - a revoked key no longer waits
       for the first tool call to surface. cached_readiness bounds the
       amplification (/health is public, pre-auth rate-limited): at most
       one real probe per TTL window per warm instance, TTL via
       BILLING_READINESS_TTL_S (seconds, default 120).

    Degraded states distinguish cause: missing_secrets (misconfiguration,
    fix the namespace) vs. error_kind (auth_error: revoked/invalid key;
    backend_unavailable: Scaleway 5xx/unreachable; api_error: unexpected
    upstream answer).

    Cold-start trade-off (documented, issue #74): the first /health on a
    cold instance (minScale: 0) costs one bounded API round-trip; within
    the TTL every answer comes from the cache in milliseconds.
    """
    # The strip mirrors env()'s trimming (review round 2): a
    # whitespace-only secret is NOT configured (it would fail
    # _auth_headers anyway) - reporting it as missing is the helpful
    # degraded state. env() itself cannot be used here: it RAISES on
    # unset variables, but this check must distinguish "missing" from
    # "set and invalid"; keep the trimming in sync with env().
    missing = [
        name
        for name in (
            "MCP_TOKEN_BILLING",
            "BILLING_SECRET_KEY",
            "BILLING_ORGANIZATION_ID",
        )
        if not (os.environ.get(name) or "").strip()
    ]
    if missing:
        return {"ready": False, "missing_secrets": missing}
    return cached_readiness(
        "billing",
        _billing_probe,
        ttl_s=_readiness_ttl_s(),
    )


def _readiness_ttl_s() -> int:
    raw = os.environ.get("BILLING_READINESS_TTL_S", "")
    try:
        return max(1, int(raw)) if raw else READINESS_TTL_S_DEFAULT
    except ValueError:
        return READINESS_TTL_S_DEFAULT


def _billing_probe() -> dict:
    """One cheap authenticated call: proves key validity + API reachability."""
    try:
        scw_api.readiness_probe()
    except scw_api.SourceUnavailable:
        return {"ready": False, "error_kind": "backend_unavailable"}
    except scw_api.BillingApiError as exc:
        # Attribute, not message text (external review): a reworded
        # message must never silently turn auth_error into api_error
        if getattr(exc, "status_code", None) in (401, 403):
            return {"ready": False, "error_kind": "auth_error"}
        return {"ready": False, "error_kind": "api_error"}
    return {"ready": True}


# scw_mcp v2.5.0-rc1 lazy_handle (upstream issue #133): the bundle-side
# replacement for the hand-rolled per-process singleton this handler grew
# around make_handle (batch 4). The closure captures the kwargs HERE at
# import - load_token runs exactly once per process, env values
# (MCP_TOKEN_BILLING, SCW_FUNCTION_NAME) are frozen at import: correct for
# Scaleway Serverless, where namespace env applies to new processes only.
# The gateway itself is still built lazily on the FIRST request, under a
# double-checked threading lock (concurrent warm-process invocations).
# Deliberate behavior change vs. the old wrapper: a missing token now
# fails LOUD at import (worker boot) instead of as a request-time 500 -
# the degraded-503 readiness path for BILLING_SECRET_KEY / ORGANIZATION_ID
# lives in the _readiness callback INSIDE the gateway and is unaffected.
handle = lazy_handle(
    token=load_token("MCP_TOKEN_BILLING"),
    tools=TOOLS,
    server_info={"name": SERVER_NAME, "version": VERSION},
    call_tool=call_tool,
    health_info={"function": os.environ.get("SCW_FUNCTION_NAME", SERVER_NAME)},
    readiness=_readiness,
    # RuntimeError covers BillingApiError (a subclass); OSError stays
    # listed because SourceUnavailable IS an OSError and must NOT map
    # to -32000 - the gateway checks unavailable_exceptions BEFORE
    # tool_error_classes, so the SourceUnavailable entry wins. Order
    # is load-bearing (external review): do not "simplify" it away.
    tool_error_classes=(RuntimeError, OSError),
    unavailable_exceptions=(scw_api.SourceUnavailable,),
    value_error_as_result=True,
)
