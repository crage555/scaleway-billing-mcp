"""Tests for the read-only billing tools (backend mocked, stdlib only)."""

from __future__ import annotations

import json
import urllib.error

import pytest

from billing import scw_api
from scw_mcp import http_client as scw_http
from billing.handler import call_tool

INVOICE = {
    "id": "11111111-1111-1111-1111-111111111111",
    "organization_id": "22222222-2222-2222-2222-222222222222",
    "start_date": "2026-12-01T00:00:00Z",
    "started_at": "2026-12-01T00:00:00Z",
    "stopped_at": "2026-12-31T23:59:59Z",
    "total": "42.50",
    "total_tax_excluded": "40.00",
    "status": "delivered",
    "number": "2026-001",
    "download_url": {
        "invoice_url": "https://example.com/invoice.pdf",
        "invoice_retry_url": "https://example.com/retry.pdf",
    },
}


def _invoice_on(start_date: str, number: int) -> dict:
    invoice = dict(INVOICE)
    invoice["id"] = f"{number:08d}-0000-0000-0000-000000000000"
    invoice["start_date"] = start_date
    invoice["number"] = f"2026-{number:03d}"
    return invoice


@pytest.fixture(autouse=True)
def _creds(monkeypatch):
    monkeypatch.setenv("BILLING_SECRET_KEY", "test-secret-key")
    monkeypatch.setenv("BILLING_ORGANIZATION_ID", "org-id-123")
    monkeypatch.setenv("MCP_TOKEN_BILLING", "t" * 40)


def test_list_invoices_envelope(monkeypatch):
    calls = []

    def fake_list(
        started_after=None, started_before=None, invoice_type=None, offset=0, limit=20
    ):
        calls.append((started_after, started_before))
        return {"invoices": [INVOICE], "total_count": 1}

    monkeypatch.setattr(scw_api, "list_invoices", fake_list)
    raw = call_tool("list_invoices", {}, None)
    out = json.loads(raw)
    assert out["total"] == 1
    assert out["truncated"] is False
    assert out["results"] == [INVOICE]
    assert calls == [(None, None)]


def test_list_invoices_filters_and_paging(monkeypatch):
    captured = {}

    def fake_list(
        started_after=None, started_before=None, invoice_type=None, offset=0, limit=20
    ):
        captured.update(after=started_after, before=started_before)
        return {"invoices": [], "total_count": 0}

    monkeypatch.setattr(scw_api, "list_invoices", fake_list)
    raw = call_tool(
        "list_invoices",
        {
            "limit": 5,
            "offset": 10,
            "started_after": "2026-01-01",
            "started_before": "2026-06-30",
        },
        None,
    )
    assert captured == {"after": "2026-01-01", "before": "2026-06-30"}
    out = json.loads(raw)
    assert out["filters"] == {
        "limit": 5,
        "offset": 10,
        "started_after": "2026-01-01",
        "started_before": "2026-06-30",
    }


def test_list_invoices_invalid_paging():
    with pytest.raises(ValueError):
        call_tool("list_invoices", {"limit": 0}, None)
    with pytest.raises(ValueError):
        call_tool("list_invoices", {"limit": 101}, None)
    with pytest.raises(ValueError):
        call_tool("list_invoices", {"offset": -1}, None)


def test_list_invoices_invalid_date():
    with pytest.raises(ValueError):
        call_tool("list_invoices", {"started_after": "not-a-date"}, None)


def test_get_invoice(monkeypatch):
    seen = []

    def fake_get(invoice_id):
        seen.append(invoice_id)
        return INVOICE

    monkeypatch.setattr(scw_api, "get_invoice", fake_get)
    out = json.loads(call_tool("get_invoice", {"invoice_id": INVOICE["id"]}, None))
    assert out == INVOICE
    assert seen == [INVOICE["id"]]


def test_get_invoice_requires_id():
    with pytest.raises(ValueError):
        call_tool("get_invoice", {}, None)
    with pytest.raises(ValueError):
        call_tool("get_invoice", {"invoice_id": 42}, None)
    with pytest.raises(ValueError):
        call_tool("get_invoice", {"invoice_id": "   "}, None)


def test_unknown_tool():
    with pytest.raises(RuntimeError, match="Unknown tool"):
        call_tool("delete_invoice", {}, None)


def test_api_list_fetches_all_pages(monkeypatch):
    """All pages are fetched and the full list returned (window slicing is wrap_result's job)."""
    pages = {
        1: {"invoices": [{"id": f"p1-{i}"} for i in range(100)], "total_count": 150},
        2: {"invoices": [{"id": f"p2-{i}"} for i in range(50)], "total_count": 150},
    }

    class FakeResp:
        def __init__(self, payload):
            self._payload = payload

        def read(self):
            return json.dumps(self._payload).encode()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        assert "page=1" in url or "page=2" in url
        page = 1 if "page=1" in url else 2
        return FakeResp(pages[page])

    monkeypatch.setattr(scw_http, "http_open", fake_open)
    # issue #87: the unfiltered default early-stops at offset+limit, so the
    # window here must span all pages to exercise the page walk
    out = scw_api.list_invoices(limit=150)
    assert len(out["invoices"]) == 150
    assert [inv["id"] for inv in out["invoices"][:100]] == [
        f"p1-{i}" for i in range(100)
    ]
    assert [inv["id"] for inv in out["invoices"][100:]] == [
        f"p2-{i}" for i in range(50)
    ]
    assert out["total_count"] == 150


def _mock_api(items, seen=None, list_key="invoices", pages=None):
    class FakeResp:
        def read(self):
            payload = (
                {list_key: pages["cur"], "total_count": pages["total"]}
                if pages is not None
                else {list_key: items, "total_count": len(items)}
            )
            return json.dumps(payload).encode()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        if seen is not None:
            seen["url"] = url
            seen["auth"] = headers["X-Auth-Token"]
        if pages is not None:
            pages["cur"] = pages["page2"] if "page=2" in url else pages["page1"]
        return FakeResp()

    return fake_open


def test_api_date_filter_local_windows(monkeypatch):
    """started_after/started_before filter locally on start_date (inclusive bounds)."""
    invoices = [
        _invoice_on("2026-10-01T00:00:00Z", 1),
        _invoice_on("2026-11-01T00:00:00Z", 2),
        _invoice_on("2026-12-01T00:00:00Z", 3),
    ]
    monkeypatch.setattr(scw_http, "http_open", _mock_api(invoices))

    out = scw_api.list_invoices()
    assert [inv["number"] for inv in out["invoices"]] == [
        "2026-001",
        "2026-002",
        "2026-003",
    ]
    assert out["total_count"] == 3

    # window containing none
    out = scw_api.list_invoices(started_after="2027-01-01")
    assert out["invoices"] == []
    assert out["total_count"] == 0

    # window containing one (inclusive on both bounds)
    out = scw_api.list_invoices(started_after="2026-11-01", started_before="2026-11-30")
    assert [inv["number"] for inv in out["invoices"]] == ["2026-002"]
    assert out["total_count"] == 1

    # window containing all, RFC 3339 filter values
    out = scw_api.list_invoices(
        started_after="2026-10-01T00:00:00Z", started_before="2026-12-31T23:59:59Z"
    )
    assert out["total_count"] == 3


def test_api_date_filter_invalid_value(monkeypatch):
    monkeypatch.setattr(scw_http, "http_open", _mock_api([INVOICE]))
    with pytest.raises(ValueError, match="started_after"):
        scw_api.list_invoices(started_after="not-a-date")


def test_api_date_filter_missing_start_date(monkeypatch):
    monkeypatch.setattr(scw_http, "http_open", _mock_api([{"id": "no-date"}]))
    with pytest.raises(scw_api.BillingApiError, match="start_date"):
        scw_api.list_invoices(started_after="2026-01-01")


def test_handler_offset_window_applied_once(monkeypatch):
    """Regression (issue #15 bug 2): offset > 0 must return the expected slice.

    wrap_result must receive the FULL list — double slicing (scw_api AND
    wrap_result both applying the offset) always yields an empty result.
    """
    invoices = [
        _invoice_on("2026-10-01T00:00:00Z", 1),
        _invoice_on("2026-11-01T00:00:00Z", 2),
        _invoice_on("2026-12-01T00:00:00Z", 3),
    ]

    def fake_list(
        started_after=None, started_before=None, invoice_type=None, offset=0, limit=20
    ):
        assert started_after is None and started_before is None
        return {"invoices": invoices, "total_count": 3}

    monkeypatch.setattr(scw_api, "list_invoices", fake_list)
    out = json.loads(call_tool("list_invoices", {"limit": 2, "offset": 1}, None))
    assert out["total"] == 3
    assert out["offset"] == 1
    assert [inv["number"] for inv in out["results"]] == ["2026-002", "2026-003"]
    assert out["truncated"] is False

    out = json.loads(call_tool("list_invoices", {"limit": 1, "offset": 1}, None))
    assert [inv["number"] for inv in out["results"]] == ["2026-002"]
    assert out["truncated"] is True


def test_api_http_error(monkeypatch):
    import io

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        raise urllib.error.HTTPError(
            url, 403, "Forbidden", {}, io.BytesIO(b'{"message": "denied"}')
        )

    monkeypatch.setattr(scw_http, "http_open", fake_open)
    with pytest.raises(scw_api.BillingApiError, match="HTTP 403"):
        scw_api.get_invoice(INVOICE["id"])


def test_api_missing_secret(monkeypatch):
    monkeypatch.delenv("BILLING_SECRET_KEY")
    with pytest.raises(scw_api.BillingApiError, match="BILLING_SECRET_KEY"):
        scw_api.get_invoice(INVOICE["id"])


def test_api_injects_auth_no_filter_params(monkeypatch):
    seen = {}
    monkeypatch.setattr(scw_http, "http_open", _mock_api([], seen))
    scw_api.list_invoices(started_after="2026-01-01", started_before="2026-06-30")
    assert seen["auth"] == "test-secret-key"
    # the API ignores started_after/started_before (issue #15) — filters are
    # applied locally, so no filter params go into the request URL
    assert "started_after" not in seen["url"]
    assert "started_before" not in seen["url"]
    # organization scoping removed for now: no organization_id is sent
    assert "organization_id" not in seen["url"]


def test_api_quotes_invoice_id(monkeypatch):
    urls = []

    class FakeResp:
        def read(self):
            return b"{}"

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        urls.append(url)
        return FakeResp()

    monkeypatch.setattr(scw_http, "http_open", fake_open)
    scw_api.get_invoice("abc/../../etc")
    assert "abc%2F..%2F..%2Fetc" in urls[0]


CONSUMPTION_ROW = {
    "product_name": "Instances",
    "resource_name": "my-server",
    "sku": "instance_S-C1-2X",
    "category_name": "Compute",
    "unit": "GB",
    "billed_quantity": "42",
    "value": {"units": "3", "nanos": 500000000, "currency_code": "EUR"},
}

DISCOUNT_ROW = {
    "mode": "value",
    "value_used": {"units": "5", "nanos": 0, "currency_code": "EUR"},
    "value_remaining": {"units": "25", "nanos": 0, "currency_code": "EUR"},
}

TAX_ROW = {
    "description": "VAT",
    "currency": "EUR",
    "rate": 0.2,
    "total_tax_value": {"units": "1", "nanos": 100000000, "currency_code": "EUR"},
}


def test_consumption_envelope_and_params(monkeypatch):
    seen = {}
    monkeypatch.setattr(
        scw_http, "http_open", _mock_api([CONSUMPTION_ROW], seen, "consumptions")
    )
    out = json.loads(call_tool("list_consumption", {}, None))
    assert out["total"] == 1
    assert out["results"] == [CONSUMPTION_ROW]
    assert out["filters"] == {"limit": 20, "offset": 0}
    assert seen["auth"] == "test-secret-key"
    assert "organization_id=org-id-123" in seen["url"]
    # default: current period, no billing_period parameter sent
    assert "billing_period" not in seen["url"]


def test_consumption_explicit_period_in_url(monkeypatch):
    seen = {}
    monkeypatch.setattr(scw_http, "http_open", _mock_api([], seen, "consumptions"))
    out = json.loads(
        call_tool("list_consumption", {"billing_period": "2026-11", "limit": 5}, None)
    )
    assert "billing_period=2026-11" in seen["url"]
    assert out["filters"] == {"limit": 5, "offset": 0, "billing_period": "2026-11"}


def test_consumption_offset_window_applied_once(monkeypatch):
    rows = [dict(CONSUMPTION_ROW, resource_name=f"r{i}") for i in range(3)]

    def fake_list(billing_period=None, offset=0, limit=20):
        assert billing_period is None
        return {"items": rows, "total_count": 3, "partial": False}

    monkeypatch.setattr(scw_api, "list_consumptions", fake_list)
    out = json.loads(call_tool("list_consumption", {"limit": 2, "offset": 1}, None))
    assert [r["resource_name"] for r in out["results"]] == ["r1", "r2"]
    assert out["truncated"] is False


def test_consumption_fetches_only_needed_pages(monkeypatch):
    """Early stop (issue #20): a small window must not fetch every page."""
    urls = []
    pages = {
        "page1": [{"id": f"a-{i}"} for i in range(100)],
        "page2": [{"id": f"b-{i}"} for i in range(3)],
        "total": 103,
        "cur": None,
    }

    class FakeResp:
        def read(self):
            return json.dumps(
                {"consumptions": pages["cur"], "total_count": pages["total"]}
            ).encode()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        urls.append(url)
        pages["cur"] = pages["page2"] if "page=2" in url else pages["page1"]
        return FakeResp()

    monkeypatch.setattr(scw_http, "http_open", fake_open)
    out = scw_api.list_consumptions(offset=0, limit=5)
    # 5 rows needed -> page 1 (100 rows) suffices, page 2 never fetched
    assert len(out["items"]) == 100
    assert out["total_count"] == 103
    assert out["partial"] is False
    assert all("page=2" not in u for u in urls)

    urls.clear()
    out = scw_api.list_consumptions(offset=50, limit=100)
    assert len(out["items"]) == 103
    assert any("page=2" in u for u in urls)


def test_consumption_missing_organization(monkeypatch):
    monkeypatch.delenv("BILLING_ORGANIZATION_ID")
    monkeypatch.setattr(scw_http, "http_open", _mock_api([], list_key="consumptions"))
    with pytest.raises(scw_api.BillingApiError, match="BILLING_ORGANIZATION_ID"):
        scw_api.list_consumptions()


def test_discounts_envelope_no_period_no_org(monkeypatch):
    seen = {}
    monkeypatch.setattr(
        scw_http, "http_open", _mock_api([DISCOUNT_ROW], seen, "discounts")
    )
    out = json.loads(call_tool("list_discounts", {}, None))
    assert out["results"] == [DISCOUNT_ROW]
    # discounts: no billing_period parameter on the endpoint, org optional
    assert "billing_period" not in seen["url"]
    assert "organization_id" not in seen["url"]


def test_taxes_params_and_envelope(monkeypatch):
    seen = {}
    monkeypatch.setattr(scw_http, "http_open", _mock_api([TAX_ROW], seen, "taxes"))
    out = json.loads(call_tool("list_taxes", {"billing_period": "2026-10"}, None))
    assert out["results"] == [TAX_ROW]
    assert out["filters"] == {"limit": 20, "offset": 0, "billing_period": "2026-10"}
    assert "organization_id=org-id-123" in seen["url"]
    assert "billing_period=2026-10" in seen["url"]


def test_invalid_billing_period_rejected():
    for bad in ("2026-13", "2026-1", "13/2026", "not-a-period"):
        with pytest.raises(ValueError):
            call_tool("list_consumption", {"billing_period": bad}, None)
    with pytest.raises(ValueError):
        call_tool("list_taxes", {"billing_period": "2026-13"}, None)


def test_future_billing_period_rejected():
    with pytest.raises(ValueError, match="future"):
        call_tool("list_consumption", {"billing_period": "2099-01"}, None)


def test_consumption_http_error(monkeypatch):
    import io

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        raise urllib.error.HTTPError(
            url, 403, "Forbidden", {}, io.BytesIO(b'{"message": "denied"}')
        )

    monkeypatch.setattr(scw_http, "http_open", fake_open)
    with pytest.raises(scw_api.BillingApiError, match="HTTP 403"):
        scw_api.list_consumptions()


def test_tool_schemas_cover_handler_params():
    """Schema-drift guard: every parameter the handler reads must be declared
    in the tool's inputSchema, and vice versa (imap-read #43 lesson)."""
    expected = {
        "list_invoices": {
            "invoice_type",
            "limit",
            "offset",
            "started_after",
            "started_before",
        },
        "get_invoice": {"invoice_id"},
        "get_invoice_pdf": {"invoice_id"},
        "export_invoices": {
            "billing_period_start_after",
            "billing_period_start_before",
            "invoice_type",
        },
        "list_invoice_lines": {"invoice_id", "limit", "offset"},
        "list_discount_lines": {"invoice_id", "limit", "offset"},
        "list_consumption": {"billing_period", "limit", "offset"},
        "list_discounts": {"limit", "offset"},
        "list_taxes": {"billing_period", "limit", "offset"},
        "list_charges": {
            "start_date_after",
            "end_date_before",
            "resource_ids",
            "skus",
            "invoice_ids",
            "clamp_to_time_range",
            "limit",
            "offset",
        },
        "list_budgets": {"limit", "offset"},
        "list_budget_alerts": {"budget_id", "limit", "offset"},
        "list_catalog_prices": {
            "global_catalog",
            "region",
            "zone",
            "datacenter",
            "product_types",
            "status",
            "limit",
            "offset",
        },
    }
    from billing.tools import TOOLS

    for tool in TOOLS:
        declared = set(tool["inputSchema"]["properties"])
        assert declared == expected[tool["name"]], tool["name"]
        assert tool["inputSchema"].get("additionalProperties") is False, tool["name"]
    assert set(expected) == {t["name"] for t in TOOLS}


def _paged_mock(monkeypatch, pages, list_key):
    class FakeResp:
        def read(self):
            return json.dumps(
                {list_key: pages["cur"], "total_count": pages["total"]}
            ).encode()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        pages["cur"] = pages["page2"] if "page=2" in url else pages["page1"]
        return FakeResp()

    monkeypatch.setattr(scw_http, "http_open", fake_open)


def test_consumption_fetch_budget_marks_partial(monkeypatch):
    """Elapsed guard: stop before the 60s function timeout, mark partial."""
    pages = {
        "page1": [{"id": f"a-{i}"} for i in range(100)],
        "page2": [{"id": f"b-{i}"} for i in range(100)],
        "total": 500,
        "cur": None,
    }
    _paged_mock(monkeypatch, pages, "consumptions")
    monkeypatch.setattr(scw_api, "FETCH_BUDGET_S", -1.0)
    out = scw_api.list_consumptions(offset=0, limit=500)
    assert len(out["items"]) == 100
    assert out["partial"] is True
    assert out["total_count"] == 500


def test_consumption_item_cap_marks_partial(monkeypatch):
    """Memory cap: at most MAX_TOTAL_ITEMS rows collected per call."""
    pages = {
        "page1": [{"id": f"a-{i}"} for i in range(100)],
        "page2": [{"id": f"b-{i}"} for i in range(100)],
        "total": 3000,
        "cur": None,
    }
    _paged_mock(monkeypatch, pages, "consumptions")
    monkeypatch.setattr(scw_api, "MAX_TOTAL_ITEMS", 150)
    out = scw_api.list_consumptions(offset=0, limit=3000)
    assert len(out["items"]) == 200
    assert out["partial"] is True
    assert out["total_count"] == 3000


def test_partial_fetch_adds_envelope_warning(monkeypatch):
    def fake_list(billing_period=None, offset=0, limit=20):
        return {"items": [CONSUMPTION_ROW], "total_count": 99, "partial": True}

    monkeypatch.setattr(scw_api, "list_consumptions", fake_list)
    out = json.loads(call_tool("list_consumption", {}, None))
    assert out["warnings"]
    assert "partial result" in out["warnings"][0]
    assert out["total"] == 99


def test_invoices_partial_flag_forwarded(monkeypatch):
    """list_invoices (full scan) also honors budget/cap partial marking."""
    monkeypatch.setattr(
        scw_http,
        "http_open",
        _mock_api([_invoice_on("2026-10-01T00:00:00Z", 1)], list_key="invoices"),
    )

    def fake_all(path, params, list_key, needed=None):
        return {"items": [INVOICE], "total_count": 99, "partial": True}

    monkeypatch.setattr(scw_api, "_list_all", fake_all)
    out = json.loads(call_tool("list_invoices", {}, None))
    assert out["warnings"] and "partial result" in out["warnings"][0]


def _clear_readiness_cache():
    from scw_mcp.cache import _readiness_cache

    _readiness_cache.clear()


def _mock_probe_ok(monkeypatch):
    import io

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        return io.BytesIO(json.dumps({"discounts": [], "total_count": 0}).encode())

    monkeypatch.setattr(scw_http, "http_open", fake_open)


def test_readiness_reports_missing_secrets(monkeypatch):
    from billing.handler import _readiness

    _clear_readiness_cache()
    _mock_probe_ok(monkeypatch)
    out = _readiness()
    assert out == {"ready": True}

    monkeypatch.delenv("BILLING_SECRET_KEY")
    _clear_readiness_cache()
    out = _readiness()
    assert out["ready"] is False
    assert out["missing_secrets"] == ["BILLING_SECRET_KEY"]

    monkeypatch.delenv("BILLING_ORGANIZATION_ID")
    monkeypatch.delenv("MCP_TOKEN_BILLING")
    out = _readiness()
    assert out["ready"] is False
    assert set(out["missing_secrets"]) == {
        "BILLING_SECRET_KEY",
        "BILLING_ORGANIZATION_ID",
        "MCP_TOKEN_BILLING",
    }


def test_source_unavailable_on_transport_error(monkeypatch):
    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(scw_http, "http_open", fake_open)
    with pytest.raises(scw_api.SourceUnavailable, match="unreachable"):
        scw_api.get_invoice(INVOICE["id"])


def test_source_unavailable_on_5xx(monkeypatch):
    import io

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        raise urllib.error.HTTPError(
            url, 503, "Service Unavailable", {}, io.BytesIO(b'{"message": "busy"}')
        )

    monkeypatch.setattr(scw_http, "http_open", fake_open)
    with pytest.raises(scw_api.SourceUnavailable, match="HTTP 503"):
        scw_api.get_invoice(INVOICE["id"])


def test_4xx_stays_a_tool_error(monkeypatch):
    import io

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        raise urllib.error.HTTPError(
            url, 403, "Forbidden", {}, io.BytesIO(b'{"message": "denied"}')
        )

    monkeypatch.setattr(scw_http, "http_open", fake_open)
    with pytest.raises(scw_api.BillingApiError, match="HTTP 403"):
        scw_api.get_invoice(INVOICE["id"])


def test_transient_5xx_is_retried(monkeypatch):
    """get_with_retry: a single transient 503 no longer fails the call."""
    calls = []

    class FakeResp:
        def read(self):
            return json.dumps([INVOICE]).encode()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        calls.append(url)
        if len(calls) == 1:
            import io

            raise urllib.error.HTTPError(
                url, 503, "Service Unavailable", {}, io.BytesIO(b"busy")
            )
        return FakeResp()

    monkeypatch.setattr(scw_http, "http_open", fake_open)
    out = scw_api.get_invoice(INVOICE["id"])
    assert out == [INVOICE]
    assert len(calls) == 2


def test_4xx_is_not_retried(monkeypatch):
    """4xx raises immediately - no wasted retry, no extra latency."""
    calls = []
    import io

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        calls.append(url)
        raise urllib.error.HTTPError(
            url, 403, "Forbidden", {}, io.BytesIO(b'{"message": "denied"}')
        )

    monkeypatch.setattr(scw_http, "http_open", fake_open)
    with pytest.raises(scw_api.BillingApiError, match="HTTP 403"):
        scw_api.get_invoice(INVOICE["id"])
    assert len(calls) == 1


# ---- list_charges (issue #22) ----

CHARGE = {
    "resource_id": "33333333-3333-3333-3333-333333333333",
    "resource_name": "my-bucket",
    "sku": "/storage/obj/usage-new-gen-bucket-standard/fr-par",
    "start_date": "2026-12-01T00:00:00Z",
    "end_date": "2026-12-31T23:59:59Z",
    "value": "0.01",
    "currency_code": "EUR",
}


def test_list_charges_envelope(monkeypatch):
    captured = {}

    def fake_charges(**kwargs):
        captured.update(kwargs)
        return {"items": [CHARGE], "total_count": 1, "partial": False}

    monkeypatch.setattr(scw_api, "list_charges", fake_charges)
    raw = call_tool("list_charges", {}, None)
    out = json.loads(raw)
    assert out["total"] == 1
    assert out["results"] == [CHARGE]
    assert out["filters"] == {"limit": 20, "offset": 0}
    assert captured["offset"] == 0
    assert captured["limit"] == 20
    assert captured["start_date_after"] is None


def test_list_charges_args_forwarded_and_echoed(monkeypatch):
    captured = {}

    def fake_charges(**kwargs):
        captured.update(kwargs)
        return {"items": [], "total_count": 0, "partial": False}

    monkeypatch.setattr(scw_api, "list_charges", fake_charges)
    args = {
        "start_date_after": "2026-12-01",
        "end_date_before": "2026-12-31T23:59:59Z",
        "resource_ids": ["res-1", "res-2"],
        "skus": ["/storage/obj"],
        "invoice_ids": ["inv-1"],
        "clamp_to_time_range": True,
        "limit": 5,
        "offset": 2,
    }
    out = json.loads(call_tool("list_charges", args, None))
    assert captured["start_date_after"] == "2026-12-01"
    assert captured["end_date_before"] == "2026-12-31T23:59:59Z"
    assert captured["resource_ids"] == ["res-1", "res-2"]
    assert captured["skus"] == ["/storage/obj"]
    assert captured["clamp_to_time_range"] is True
    assert out["filters"] == args


def test_list_charges_invalid_args():
    with pytest.raises(ValueError):
        call_tool("list_charges", {"resource_ids": "not-a-list"}, None)
    with pytest.raises(ValueError):
        call_tool("list_charges", {"resource_ids": ["ok", ""]}, None)
    with pytest.raises(ValueError):
        call_tool("list_charges", {"clamp_to_time_range": "yes"}, None)
    with pytest.raises(ValueError):
        call_tool("list_charges", {"skus": [42]}, None)


def test_list_charges_invalid_date_rejected(monkeypatch):
    def fake_charges(**kwargs):  # pragma: no cover - must not be reached
        raise AssertionError("backend must not be called on invalid input")

    monkeypatch.setattr(scw_api, "list_charges", fake_charges)
    with pytest.raises(ValueError):
        call_tool("list_charges", {"start_date_after": "yesterday"}, None)


def test_list_charges_start_after_end_rejected():
    # validation happens in scw_api.list_charges BEFORE any HTTP call
    with pytest.raises(ValueError, match="start_date_after"):
        call_tool(
            "list_charges",
            {"start_date_after": "2026-12-31", "end_date_before": "2026-12-01"},
            None,
        )


def test_list_charges_token_walk(monkeypatch):
    """Token pagination: walks next_page_token until the window is filled."""
    seen_tokens = []
    pages = [
        {
            "charges": [dict(CHARGE, resource_id=f"page1-{i}") for i in range(3)],
            "next_page_token": "tok-2",
            "total_count": 7,
        },
        {
            "charges": [dict(CHARGE, resource_id=f"page2-{i}") for i in range(3)],
            "next_page_token": "tok-3",
            "total_count": 7,
        },
        {
            "charges": [dict(CHARGE, resource_id=f"page3-{i}") for i in range(1)],
            "total_count": 7,
        },
    ]

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        import io

        if "page_token" in url:
            token = url.split("page_token=")[1].split("&")[0]
            seen_tokens.append(token)
            page = pages[1] if token == "tok-2" else pages[2]
        else:
            page = pages[0]
        return io.BytesIO(json.dumps(page).encode())

    monkeypatch.setattr(scw_http, "http_open", fake_open)
    out = json.loads(call_tool("list_charges", {"limit": 7}, None))
    assert out["total"] == 7
    assert len(out["results"]) == 7
    assert seen_tokens == ["tok-2", "tok-3"]


def test_list_charges_string_list_stripped(monkeypatch):
    """External review: padded list items reached the API unstripped."""
    captured = {}

    def fake(**kwargs):
        captured.update(kwargs)
        return {"items": [CHARGE], "total_count": 1, "partial": False}

    monkeypatch.setattr(scw_api, "list_charges", fake)
    json.loads(
        call_tool("list_charges", {"resource_ids": ["  res-1  ", "res-2"]}, None)
    )
    assert captured["resource_ids"] == ["res-1", "res-2"]


def test_list_charges_early_stop_and_params(monkeypatch):
    """Early stop once offset+limit rows are collected; org from env; params passed."""
    requests = []

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        import io

        requests.append(url)
        page = {
            "charges": [dict(CHARGE, resource_id=f"r-{i}") for i in range(100)],
            "next_page_token": "more",
            "total_count": 250,
        }
        return io.BytesIO(json.dumps(page).encode())

    monkeypatch.setattr(scw_http, "http_open", fake_open)
    out = json.loads(
        call_tool(
            "list_charges",
            {
                "limit": 5,
                "offset": 10,
                "start_date_after": "2026-12-01",
                "clamp_to_time_range": True,
            },
            None,
        )
    )
    assert len(requests) == 1  # 100 rows >= offset+limit -> no second page
    assert "organization_id=org-id-123" in requests[0]
    assert "start_date_after=2026-12-01" in requests[0]
    assert "clamp_to_time_range=true" in requests[0]
    assert "page_size=100" in requests[0]
    assert out["total"] == 250
    assert [r["resource_id"] for r in out["results"]] == [
        f"r-{i}" for i in range(10, 15)
    ]


def test_list_charges_skus_filter_is_sent_and_applied(monkeypatch):
    """Issue #103: lowercase repeated skus reaches FinOps and only matches return."""
    import io
    import urllib.parse as up

    captured = []
    other = dict(CHARGE, sku="/storage/obj/other", resource_id="other")
    charges = [CHARGE, other]

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        captured.append(url)
        return io.BytesIO(
            json.dumps({"charges": charges, "total_count": len(charges)}).encode()
        )

    monkeypatch.setattr(scw_http, "http_open", fake_open)
    out = scw_api.list_charges(skus=[CHARGE["sku"]])

    assert len(captured) == 1
    query = up.parse_qs(up.urlparse(captured[0]).query)
    assert query["skus"] == [CHARGE["sku"]]
    assert "SKUs" not in query

    # two SKUs pin the REPEATED param form (doseq), not comma-joined
    captured.clear()
    scw_api.list_charges(skus=[CHARGE["sku"], "/storage/obj/other"])
    query = up.parse_qs(up.urlparse(captured[0]).query)
    assert query["skus"] == [CHARGE["sku"], "/storage/obj/other"]
    assert [c["resource_id"] for c in out["items"]] == [CHARGE["resource_id"]]
    assert out["total_count"] == 1


def test_list_charges_skus_excludes_unmatched_when_backend_ignores_filter(monkeypatch):
    import io

    other = dict(CHARGE, sku="/storage/obj/other", resource_id="other")
    charges = [CHARGE, other]

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        return io.BytesIO(
            json.dumps({"charges": charges, "total_count": len(charges)}).encode()
        )

    monkeypatch.setattr(scw_http, "http_open", fake_open)
    out = scw_api.list_charges(skus=[CHARGE["sku"]])
    assert [c["resource_id"] for c in out["items"]] == [CHARGE["resource_id"]]
    assert out["total_count"] == 1


def test_list_charges_resource_and_invoice_ids_repeated_and_filtered(monkeypatch):
    """Issue #103 cluster: resource_ids/invoice_ids as REPEATED snake_case
    params (SDK form) + local safety net when the backend ignores them."""
    import io
    import urllib.parse as up

    captured = []

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        captured.append(url)
        charges = [
            CHARGE,
            dict(CHARGE, resource_id="res-other", invoice_id="inv-other"),
            dict(CHARGE, resource_id="res-2", invoice_id="inv-2"),
        ]
        return io.BytesIO(
            json.dumps({"charges": charges, "total_count": len(charges)}).encode()
        )

    monkeypatch.setattr(scw_http, "http_open", fake_open)

    out = scw_api.list_charges(
        resource_ids=[CHARGE["resource_id"], "res-2"],
        invoice_ids=["inv-2"],
    )
    query = up.parse_qs(up.urlparse(captured[0]).query)
    assert query["resource_ids"] == [CHARGE["resource_id"], "res-2"]
    assert query["invoice_ids"] == ["inv-2"]
    assert "resourceIds" not in query and "invoiceIds" not in query
    # both filters compose: only inv-2's row survives (safety net over a
    # backend that returned everything)
    assert [c["resource_id"] for c in out["items"]] == ["res-2"]
    assert out["total_count"] == 1


def test_list_charges_date_and_clamp_keys_sdk_form(monkeypatch):
    """The same key cluster: dates and clamp must be snake_case on the wire."""
    import io
    import urllib.parse as up

    captured = []

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        captured.append(url)
        return io.BytesIO(json.dumps({"charges": [CHARGE], "total_count": 1}).encode())

    monkeypatch.setattr(scw_http, "http_open", fake_open)
    scw_api.list_charges(start_date_after="2026-12-01", clamp_to_time_range=True)
    query = up.parse_qs(up.urlparse(captured[0]).query)
    assert query["start_date_after"] == ["2026-12-01T00:00:00Z"]
    assert query["clamp_to_time_range"] == ["true"]
    assert "startDateAfter" not in query and "clampToTimeRange" not in query


# ---- list_budgets / list_budget_alerts (issue #44) ----

BUDGET = {
    "id": "44444444-4444-4444-4444-444444444444",
    "organization_id": "22222222-2222-2222-2222-222222222222",
    "name": "mcp-hub-monthly",
    "consumption_limit": {"units": "10", "nanos": 0},
    "enabled": True,
    "alerts": [
        {"id": "55555555-5555-5555-5555-555555555555", "threshold": 80},
    ],
}
ALERT = {
    "id": "55555555-5555-5555-5555-555555555555",
    "threshold": 80,
    "budget_id": BUDGET["id"],
    "budget_name": BUDGET["name"],
}


def test_list_budgets_envelope(monkeypatch):
    calls = []

    def fake(offset=0, limit=20):
        calls.append((offset, limit))
        return {"items": [BUDGET], "total_count": 1, "partial": False}

    monkeypatch.setattr(scw_api, "list_budgets", fake)
    out = json.loads(call_tool("list_budgets", {}, None))
    assert out["total"] == 1
    assert out["results"] == [BUDGET]
    assert out["filters"] == {"limit": 20, "offset": 0}
    assert calls == [(0, 20)]


def test_list_budget_alerts_filter_forwarded(monkeypatch):
    captured = {}

    def fake(budget_id=None):
        captured.update(budget_id=budget_id)
        return {"items": [ALERT], "total_count": 1, "partial": False}

    monkeypatch.setattr(scw_api, "list_budget_alerts", fake)
    out = json.loads(
        call_tool("list_budget_alerts", {"budget_id": BUDGET["id"], "limit": 5}, None)
    )
    assert captured == {"budget_id": BUDGET["id"]}
    assert out["filters"] == {"limit": 5, "offset": 0, "budget_id": BUDGET["id"]}
    assert out["results"] == [ALERT]


def test_list_budget_alerts_offset_window_applied_once(monkeypatch):
    """Regression (external review): list_budget_alerts used to slice the
    flattened window in scw_api AND pass offset to wrap_result again -
    alerts[offset:offset+limit][offset:offset+limit]. With offset=2 the
    client got rows [4:6] instead of [2:4]. The invariant holds again:
    the window is applied exactly once, by wrap_result."""
    import io

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        alerts = [{"id": f"a-{i}", "threshold": i} for i in range(4)]
        budgets = [
            {"id": "b-1", "name": "one", "alerts": alerts[:2]},
            {"id": "b-2", "name": "two", "alerts": alerts[2:]},
        ]
        return io.BytesIO(json.dumps({"budgets": budgets, "total_count": 2}).encode())

    monkeypatch.setattr(scw_http, "http_open", fake_open)
    out = json.loads(call_tool("list_budget_alerts", {"offset": 2, "limit": 2}, None))
    assert out["total"] == 4
    assert [r["id"] for r in out["results"]] == ["a-2", "a-3"]


def test_list_budget_alerts_invalid_args():
    with pytest.raises(ValueError):
        call_tool("list_budget_alerts", {"budget_id": ""}, None)
    with pytest.raises(ValueError):
        call_tool("list_budget_alerts", {"budget_id": 42}, None)


def test_list_budgets_org_and_paths(monkeypatch):
    """Budgets live in the STABLE billing/v2 API (not v2beta1 - live 404 lesson)."""
    requests = []

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        import io

        requests.append(url)
        page = {"budgets": [{"id": "x"}], "total_count": 1}
        return io.BytesIO(json.dumps(page).encode())

    monkeypatch.setattr(scw_http, "http_open", fake_open)
    json.loads(call_tool("list_budgets", {}, None))
    json.loads(call_tool("list_budget_alerts", {"budget_id": "b-1"}, None))
    # both tools fetch budgets from billing/v2 (alerts are flattened
    # client-side - there is no list-alerts endpoint)
    assert len(requests) == 2
    for url in requests:
        assert url.startswith("https://api.scaleway.com/billing/v2/budgets?")
        assert "organization_id=org-id-123" in url


def test_list_budget_alerts_flattening(monkeypatch):
    """Alerts are inlined per budget; the tool flattens them with join keys."""

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        import io

        page = {"budgets": [BUDGET], "total_count": 1}
        return io.BytesIO(json.dumps(page).encode())

    monkeypatch.setattr(scw_http, "http_open", fake_open)
    out = json.loads(call_tool("list_budget_alerts", {}, None))
    assert out["total"] == 1
    assert out["results"] == [ALERT]
    assert out["results"][0]["budget_id"] == BUDGET["id"]
    assert out["results"][0]["budget_name"] == BUDGET["name"]


# ---- list_catalog_prices (issue #45) ----

PRODUCT = {
    "sku": "/storage/obj/usage-new-gen-bucket-standard/fr-par",
    "product_name": "Standard Multi-AZ",
    "category_name": "Object Storage",
    "locality": "fr-par",
    "retail_price": {"currency_code": "EUR", "units": "0", "nanos": 10000000},
    "unit_of_measure": "gigabyte_hour",
    "status": "ga",
}


def test_list_catalog_prices_no_auth_and_params(monkeypatch):
    """Catalog call: no X-Auth-Token header, catalog base URL, params on the wire."""
    seen = {}

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        import io

        seen["url"] = url
        seen["headers"] = headers
        page = {"products": [PRODUCT], "total_count": 1}
        return io.BytesIO(json.dumps(page).encode())

    monkeypatch.setattr(scw_http, "http_open", fake_open)
    out = json.loads(
        call_tool(
            "list_catalog_prices",
            {"region": "fr-par", "product_types": ["object_storage"], "limit": 5},
            None,
        )
    )
    assert seen["url"].startswith(
        "https://api.scaleway.com/product-catalog/v2alpha1/public-catalog/products?"
    )
    assert "region=fr-par" in seen["url"]
    assert "product_types=object_storage" in seen["url"]
    assert "page_size=100" in seen["url"]
    # public endpoint: no secret key header. (v2.4.0-rc1: get_with_retry
    # now passes the User-Agent explicitly to http_open instead of None -
    # the wire request is identical, UA was added by http_open before.)
    assert "X-Auth-Token" not in (seen["headers"] or {})
    assert out["total"] == 1
    assert out["results"] == [PRODUCT]
    assert out["filters"]["region"] == "fr-par"


def test_list_catalog_prices_locality_rules():
    # no locality -> readable error before any HTTP call
    with pytest.raises(ValueError, match="exactly one locality"):
        call_tool("list_catalog_prices", {}, None)
    # two localities -> same readable error
    with pytest.raises(ValueError, match="exactly one locality"):
        call_tool("list_catalog_prices", {"region": "fr-par", "zone": "fr-par-1"}, None)


def test_list_catalog_prices_global_false_plus_region_valid(monkeypatch):
    """External review: global_catalog=False is an explicit 'not global' -
    together with a region it is exactly ONE locality and must succeed."""
    seen = {}

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        import io

        seen["url"] = url
        page = {"products": [], "total_count": 0}
        return io.BytesIO(json.dumps(page).encode())

    monkeypatch.setattr(scw_http, "http_open", fake_open)
    out = json.loads(
        call_tool(
            "list_catalog_prices", {"global_catalog": False, "region": "fr-par"}, None
        )
    )
    assert "global=false" in seen["url"] and "region=fr-par" in seen["url"]
    assert out["total"] == 0


def test_list_catalog_prices_partial_and_hints_coexist(monkeypatch):
    """External review: partial warnings used to swallow envelope hints
    ('_partial_warning(data) or data.get("hints")') - both must surface."""
    data = {
        "items": [],
        "total_count": 0,
        "partial": True,
        "hints": ["zonal product_types (gpu) return 0 rows ..."],
    }

    def fake(**kwargs):
        return data

    monkeypatch.setattr(scw_api, "list_catalog_prices", fake)
    out = json.loads(
        call_tool(
            "list_catalog_prices",
            {"global_catalog": True, "limit": 5},
            None,
        )
    )
    assert len(out["warnings"]) == 2
    assert "partial result" in out["warnings"][0]
    assert out["warnings"][1] == data["hints"][0]


def test_list_catalog_prices_global(monkeypatch):
    seen = {}

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        import io

        seen["url"] = url
        page = {"products": [], "total_count": 0}
        return io.BytesIO(json.dumps(page).encode())

    monkeypatch.setattr(scw_http, "http_open", fake_open)
    json.loads(call_tool("list_catalog_prices", {"global_catalog": True}, None))
    assert "global=true" in seen["url"]


def test_list_catalog_prices_invalid_args():
    # empty string counts as unset (consistent with the date validators)
    # -> then the locality rule fires, before any HTTP call
    with pytest.raises(ValueError, match="exactly one locality"):
        call_tool("list_catalog_prices", {"region": ""}, None)
    with pytest.raises(ValueError):
        call_tool("list_catalog_prices", {"product_types": "storage"}, None)
    with pytest.raises(ValueError):
        call_tool("list_catalog_prices", {"global_catalog": "yes"}, None)


# ---- catalog bug fixes (issue #51) ----


def test_catalog_multi_product_types_repeated_params(monkeypatch):
    """Multi-value product_types must become REPEATED query params, not a
    comma-joined single value (the API rejects the join with HTTP 400)."""
    seen = {}

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        import io

        seen["url"] = url
        page = {"products": [], "total_count": 0}
        return io.BytesIO(json.dumps(page).encode())

    monkeypatch.setattr(scw_http, "http_open", fake_open)
    json.loads(
        call_tool(
            "list_catalog_prices",
            {"region": "fr-par", "product_types": ["instance", "object_storage"]},
            None,
        )
    )
    assert "product_types=instance" in seen["url"]
    assert "product_types=object_storage" in seen["url"]
    assert "instance%2Cobject_storage" not in seen["url"].replace("%2c", "%2C")
    assert "instance,object_storage" not in seen["url"]


def test_catalog_zonal_mismatch_hint(monkeypatch):
    """Zonal product_types + region locality + empty result -> envelope hint."""

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        import io

        page = {"products": [], "total_count": 0}
        return io.BytesIO(json.dumps(page).encode())

    monkeypatch.setattr(scw_http, "http_open", fake_open)
    out = json.loads(
        call_tool(
            "list_catalog_prices",
            {"region": "fr-par", "product_types": ["instance"]},
            None,
        )
    )
    assert out["results"] == []
    assert any(
        "zonal product_types (instance)" in w and "fr-par-1" in w
        for w in out.get("warnings", [])
    )


def test_catalog_zonal_types_with_zone_no_hint(monkeypatch):
    """Matching locality (zone) with rows must not produce a hint."""

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        import io

        page = {"products": [PRODUCT], "total_count": 1}
        return io.BytesIO(json.dumps(page).encode())

    monkeypatch.setattr(scw_http, "http_open", fake_open)
    out = json.loads(
        call_tool(
            "list_catalog_prices",
            {"zone": "fr-par-1", "product_types": ["instance"]},
            None,
        )
    )
    assert out["results"] == [PRODUCT]
    assert "warnings" not in out or not out["warnings"]


# ---- 429 handling (issue #49) ----


def test_429_with_retry_after_header_in_message(monkeypatch):
    """Upstream 429 passes its Retry-After through to the error message."""
    import io

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        raise urllib.error.HTTPError(
            url,
            429,
            "Too Many Requests",
            {"Retry-After": "7"},
            io.BytesIO(b"rate limited"),
        )

    monkeypatch.setattr(scw_http, "http_open", fake_open)
    with pytest.raises(scw_api.BillingApiError, match="retry after 7s"):
        scw_api.get_invoice("some-id")


def test_429_without_retry_after_clean_message(monkeypatch):
    import io

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        raise urllib.error.HTTPError(
            url, 429, "Too Many Requests", {}, io.BytesIO(b"rate limited")
        )

    monkeypatch.setattr(scw_http, "http_open", fake_open)
    with pytest.raises(scw_api.BillingApiError, match="HTTP 429"):
        scw_api.get_invoice("some-id")


# ---- status short-form mapping + list status (issue #51 live feedback) ----


def test_catalog_status_short_forms_mapped(monkeypatch):
    """ga/beta/eol are mapped server-side to the API's long forms."""
    seen = {}

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        import io

        seen["url"] = url
        page = {"products": [], "total_count": 0}
        return io.BytesIO(json.dumps(page).encode())

    monkeypatch.setattr(scw_http, "http_open", fake_open)
    json.loads(
        call_tool(
            "list_catalog_prices",
            {"region": "fr-par", "status": ["ga", "beta", "eol"]},
            None,
        )
    )
    assert "status=general_availability" in seen["url"]
    assert "status=public_beta" in seen["url"]
    assert "status=end_of_life" in seen["url"]
    assert "status=ga" not in seen["url"]


def test_catalog_status_list_stripped_and_empty_rejected(monkeypatch):
    """Review round 5: a status LIST used to travel unstripped (" ga "
    -> HTTP 400) and [] silently meant "no filter". Both fixed: items
    are stripped, [] is a readable ValueError - the same [] semantics
    as product_types."""
    import io

    seen = {}

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        seen["url"] = url
        page = {"products": [], "total_count": 0}
        return io.BytesIO(json.dumps(page).encode())

    monkeypatch.setattr(scw_http, "http_open", fake_open)
    json.loads(
        call_tool(
            "list_catalog_prices",
            {"global_catalog": True, "status": [" ga ", "public_beta"]},
            None,
        )
    )
    # the strip worked: " ga " reached STATUS_SHORT_FORMS as "ga" and
    # expanded to the full form - unstripped it would have stayed
    # percent-encoded garbage on the wire
    assert "status=general_availability" in seen["url"]
    assert "status=public_beta" in seen["url"]
    assert "ga%20" not in seen["url"]

    with pytest.raises(ValueError, match="non-empty list"):
        call_tool("list_catalog_prices", {"global_catalog": True, "status": []}, None)


def test_catalog_status_single_string_accepted(monkeypatch):
    """A bare status string is accepted and normalized to one value."""
    seen = {}

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        import io

        seen["url"] = url
        page = {"products": [], "total_count": 0}
        return io.BytesIO(json.dumps(page).encode())

    monkeypatch.setattr(scw_http, "http_open", fake_open)
    out = json.loads(
        call_tool(
            "list_catalog_prices",
            {"region": "fr-par", "status": "general_availability"},
            None,
        )
    )
    assert "status=general_availability" in seen["url"]
    assert out["filters"]["status"] == ["general_availability"]


def test_catalog_status_invalid_rejected():
    with pytest.raises(ValueError):
        call_tool("list_catalog_prices", {"region": "fr-par", "status": 42}, None)
    with pytest.raises(ValueError):
        call_tool(
            "list_catalog_prices", {"region": "fr-par", "status": ["ok", ""]}, None
        )


# ---- get_invoice_pdf (issue #23) ----

PDF_BYTES = b"%PDF-1.4 fake invoice content"
PDF_B64 = __import__("base64").b64encode(PDF_BYTES).decode()
ISSUED_INVOICE = dict(INVOICE, download_url={"invoice_url": "https://scw/invoice.pdf"})
VOIDED_INVOICE = dict(INVOICE, download_url=None)


def _mock_pdf_api(monkeypatch, invoice, download_body=None):
    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        import io

        if url.endswith("/download"):
            body = download_body or {
                "content": PDF_B64,
                "content_type": "application/pdf",
            }
            return io.BytesIO(json.dumps(body).encode())
        return io.BytesIO(json.dumps(invoice).encode())

    monkeypatch.setattr(scw_http, "http_open", fake_open)


def test_get_invoice_pdf_happy_path(monkeypatch):
    _mock_pdf_api(monkeypatch, ISSUED_INVOICE)
    raw = call_tool("get_invoice_pdf", {"invoice_id": INVOICE["id"]}, None)
    out = json.loads(raw)
    import base64 as b64

    assert out["invoice_id"] == INVOICE["id"]
    assert out["mime_type"] == "application/pdf"
    assert out["size_bytes"] == len(PDF_BYTES)
    assert b64.b64decode(out["data_base64"]) == PDF_BYTES


def test_get_invoice_pdf_voided_clear_error(monkeypatch):
    _mock_pdf_api(monkeypatch, VOIDED_INVOICE)
    with pytest.raises(scw_api.BillingApiError, match="voided or not issued yet"):
        call_tool("get_invoice_pdf", {"invoice_id": INVOICE["id"]}, None)


def test_get_invoice_pdf_non_pdf_rejected(monkeypatch):
    import base64 as b64

    fake = {
        "content": b64.b64encode(b"not a pdf").decode(),
        "content_type": "application/pdf",
    }
    _mock_pdf_api(monkeypatch, ISSUED_INVOICE, download_body=fake)
    with pytest.raises(scw_api.BillingApiError, match="non-PDF"):
        call_tool("get_invoice_pdf", {"invoice_id": INVOICE["id"]}, None)


def test_get_invoice_pdf_size_cap(monkeypatch):
    monkeypatch.setenv("BILLING_MAX_PDF_BYTES", "10")
    _mock_pdf_api(monkeypatch, ISSUED_INVOICE)
    with pytest.raises(scw_api.BillingApiError, match="above the 10-byte cap"):
        call_tool("get_invoice_pdf", {"invoice_id": INVOICE["id"]}, None)


def test_get_invoice_pdf_invalid_args():
    with pytest.raises(ValueError):
        call_tool("get_invoice_pdf", {"invoice_id": ""}, None)
    with pytest.raises(ValueError):
        call_tool("get_invoice_pdf", {}, None)


# ---- export_invoices (issue #78) ----

CSV_TEXT = "id,number,state,total_taxed\n11111111-…,2026-001,delivered,42.50\n"


def _mock_export_api(monkeypatch, body=None):
    import base64 as b64
    import io

    captured = {}

    payload = body or {
        "content": b64.b64encode(CSV_TEXT.encode()).decode(),
        "content_type": "text/csv",
    }

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        captured["url"] = url
        return io.BytesIO(json.dumps(payload).encode())

    monkeypatch.setattr(scw_http, "http_open", fake_open)
    return captured


def test_export_invoices_happy_path_with_filters(monkeypatch):
    captured = _mock_export_api(monkeypatch)
    out = json.loads(
        call_tool(
            "export_invoices",
            {
                "billing_period_start_after": "2026-01-01",
                "billing_period_start_before": "2026-12-31",
                "invoice_type": "periodic",
            },
            None,
        )
    )
    assert out["mime_type"] == "text/csv"
    assert out["size_bytes"] == len(CSV_TEXT.encode())
    assert out["data_text"] == CSV_TEXT
    assert "/export-invoices?" in captured["url"]
    assert "organization_id=org-id-123" in captured["url"]
    assert "billing_period_start_after=2026-01-01T00%3A00%3A00Z" in captured["url"]
    assert "billing_period_start_before=2026-12-31T00%3A00%3A00Z" in captured["url"]
    assert "invoice_type=periodic" in captured["url"]


def test_export_invoices_no_filters_scope_only(monkeypatch):
    captured = _mock_export_api(monkeypatch)
    out = json.loads(call_tool("export_invoices", {}, None))
    assert out["data_text"] == CSV_TEXT
    assert "organization_id=org-id-123" in captured["url"]
    assert "billing_period" not in captured["url"]
    assert "invoice_type" not in captured["url"]


def test_export_invoices_invalid_invoice_type():
    with pytest.raises(ValueError, match="periodic, purchase, credit_note"):
        call_tool("export_invoices", {"invoice_type": "monthly"}, None)


def test_export_invoices_credit_note_accepted(monkeypatch):
    captured = _mock_export_api(monkeypatch)
    json.loads(call_tool("export_invoices", {"invoice_type": "credit_note"}, None))
    assert "invoice_type=credit_note" in captured["url"]


def test_export_invoices_bad_date():
    with pytest.raises(ValueError, match="not a valid date"):
        call_tool("export_invoices", {"billing_period_start_after": "Januar"}, None)


def test_export_invoices_size_cap(monkeypatch):
    monkeypatch.setenv("BILLING_MAX_CSV_BYTES", "10")
    _mock_export_api(monkeypatch)
    with pytest.raises(scw_api.BillingApiError, match="above the 10-byte cap"):
        call_tool("export_invoices", {}, None)


def test_export_cap_governs_encoded_wire_length(monkeypatch):
    """External review: the cap governs the BASE64 payload that travels in
    the JSON-RPC response, not the decoded bytes - a payload that fits the
    cap decoded but exceeds it encoded must be rejected (4 MiB decoded
    would be ~5.33 MiB on the wire against the 6 MiB response limit)."""
    import base64 as b64

    content = b64.b64encode(b"0123456789abcdef").decode()  # 24 chars encoded
    assert len(b64.b64decode(content)) == 16  # 16 decoded - under a 20 cap
    _mock_export_api(monkeypatch, body={"content": content})
    monkeypatch.setenv("BILLING_MAX_CSV_BYTES", "20")
    with pytest.raises(scw_api.BillingApiError, match="base64-encoded"):
        call_tool("export_invoices", {}, None)


def test_api_error_message_carries_no_upstream_body(monkeypatch):
    """External review (SAS-10 spirit): upstream response bodies may carry
    internal details - the client message is status+path only, the body
    goes to the server log."""
    import io

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        raise urllib.error.HTTPError(
            url,
            400,
            "Bad Request",
            {},
            io.BytesIO(b'{"message": "internal-detail-Xy9"}'),
        )

    monkeypatch.setattr(scw_http, "http_open", fake_open)
    with pytest.raises(scw_api.BillingApiError, match="HTTP 400") as exc_info:
        scw_api._get_json("/invoices")
    assert "internal-detail-Xy9" not in str(exc_info.value)
    assert exc_info.value.status_code == 400


def test_api_error_status_code_attribute_on_429(monkeypatch):
    """The classification attribute is pinned for the rate-limit path too."""
    import io

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        raise urllib.error.HTTPError(
            url,
            429,
            "Too Many Requests",
            {"Retry-After": "7"},
            io.BytesIO(b"{}"),
        )

    monkeypatch.setattr(scw_http, "http_open", fake_open)
    with pytest.raises(scw_api.BillingApiError, match="retry after 7s") as ei:
        scw_api._get_json("/invoices")
    assert ei.value.status_code == 429


def test_get_json_appends_params_with_amp_when_path_has_query(monkeypatch):
    """External review: a path that already carries a query string gets
    '&' instead of a broken second '?'."""
    import io

    seen = {}

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        seen["url"] = url
        return io.BytesIO(json.dumps({}).encode())

    monkeypatch.setattr(scw_http, "http_open", fake_open)
    scw_api._get_json("/x?z=1", {"page": 2})
    assert seen["url"].count("?") == 1
    assert seen["url"].endswith("/x?z=1&page=2")


def test_export_invoices_invalid_base64(monkeypatch):
    _mock_export_api(monkeypatch, body={"content": "!!!not-base64!!!"})
    with pytest.raises(scw_api.BillingApiError, match="invalid Base64"):
        call_tool("export_invoices", {}, None)


def test_export_invoices_non_utf8(monkeypatch):
    import base64 as b64

    _mock_export_api(
        monkeypatch, body={"content": b64.b64encode(b"\xff\xfe\x00").decode()}
    )
    with pytest.raises(scw_api.BillingApiError, match="non-UTF-8"):
        call_tool("export_invoices", {}, None)


def test_export_invoices_empty_content(monkeypatch):
    _mock_export_api(monkeypatch, body={"content": ""})
    with pytest.raises(scw_api.BillingApiError, match="no CSV content"):
        call_tool("export_invoices", {}, None)


# ---- export_invoices: credit_note API-400 mapping (issue #81) ----

CREDIT_NOTE_400_BODY = (
    b'{"message": "invalid_arguments", "details": ['
    b'{"argument_name": "invoice_type", "help_message": "must be true", '
    b'"reason": "constraint"}]}'
)


def _mock_export_400(monkeypatch):
    import io

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        raise urllib.error.HTTPError(
            url, 400, "Bad Request", {}, io.BytesIO(CREDIT_NOTE_400_BODY)
        )

    monkeypatch.setattr(scw_http, "http_open", fake_open)


def test_export_invoices_credit_note_passes_through(monkeypatch):
    """Issue #81 resolved upstream: the export endpoint accepts
    invoice_type=credit_note again - the request goes through unmodified,
    no client-side mapping in the way, and a successful export returns
    the CSV envelope."""
    import base64
    import io

    captured = {}

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        captured["url"] = url
        payload = {
            "content": base64.b64encode(b"invoice_id,value\ncn-1,5.00").decode(),
            "content_type": "text/csv",
        }
        return io.BytesIO(json.dumps(payload).encode())

    monkeypatch.setattr(scw_http, "http_open", fake_open)
    out = json.loads(
        call_tool("export_invoices", {"invoice_type": "credit_note"}, None)
    )
    assert "invoice_type=credit_note" in captured["url"]
    assert out["data_text"].startswith("invoice_id,value")
    assert out["mime_type"] == "text/csv"


def test_export_invoices_other_400_keeps_generic_mapping(monkeypatch):
    _mock_export_400(monkeypatch)
    with pytest.raises(scw_api.BillingApiError, match="HTTP 400"):
        call_tool("export_invoices", {"invoice_type": "periodic"}, None)


# ---- list_invoice_lines / list_discount_lines (issue #79) ----

INVOICE_LINE = {
    "id": "line-1",
    "invoice_id": INVOICE["id"],
    "product_name": "Instances",
    "description": "GP1-XS",
    "quantity": "1",
    "unit_price": "0.0022",
    "total_untaxed": "0.40",
    "total_taxed": "0.48",
}
DISCOUNT_LINE = {
    "id": "disc-line-1",
    "invoice_id": INVOICE["id"],
    "discount_id": "disc-1",
    "description": "Free tier credit",
    "value": "-0.50",
}


def _mock_paged_api(monkeypatch, list_key, items, captured=None):
    import io

    payload = {list_key: items, "total_count": len(items)}

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        if captured is not None:
            captured["url"] = url
        return io.BytesIO(json.dumps(payload).encode())

    monkeypatch.setattr(scw_http, "http_open", fake_open)


def test_list_invoice_lines_envelope(monkeypatch):
    captured = {}
    _mock_paged_api(monkeypatch, "invoice_lines", [INVOICE_LINE], captured)
    out = json.loads(
        call_tool("list_invoice_lines", {"invoice_id": INVOICE["id"]}, None)
    )
    assert out["total"] == 1
    assert out["truncated"] is False
    assert out["results"] == [INVOICE_LINE]
    assert out["filters"]["invoice_id"] == INVOICE["id"]
    assert f"/invoices/{INVOICE['id']}/lines" in captured["url"]
    assert "page=1" in captured["url"]


def test_list_discount_lines_envelope(monkeypatch):
    captured = {}
    _mock_paged_api(monkeypatch, "discount_lines", [DISCOUNT_LINE], captured)
    out = json.loads(
        call_tool("list_discount_lines", {"invoice_id": INVOICE["id"]}, None)
    )
    assert out["total"] == 1
    assert out["results"] == [DISCOUNT_LINE]
    assert f"/invoices/{INVOICE['id']}/discount-lines" in captured["url"]


def test_list_invoice_lines_unknown_uuid(monkeypatch):
    import io

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        raise urllib.error.HTTPError(
            url, 404, "Not Found", {}, io.BytesIO(b'{"message": "not found"}')
        )

    monkeypatch.setattr(scw_http, "http_open", fake_open)
    with pytest.raises(scw_api.BillingApiError, match="HTTP 404"):
        call_tool("list_invoice_lines", {"invoice_id": "no-such-uuid"}, None)


def test_list_invoice_lines_invalid_args():
    with pytest.raises(ValueError, match="invoice_id"):
        call_tool("list_invoice_lines", {"invoice_id": ""}, None)
    with pytest.raises(ValueError, match="limit"):
        call_tool("list_invoice_lines", {"invoice_id": INVOICE["id"], "limit": 0}, None)


# ---- list_charges: RFC 3339 normalization of window params (issue #84) ----


def _mock_charges_api(monkeypatch):
    import io

    captured = {}

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        captured["url"] = url
        return io.BytesIO(json.dumps({"charges": [], "total_count": 0}).encode())

    monkeypatch.setattr(scw_http, "http_open", fake_open)
    return captured


def test_list_charges_date_only_becomes_rfc3339_midnight_utc(monkeypatch):
    captured = _mock_charges_api(monkeypatch)
    scw_api.list_charges(start_date_after="2026-12-01", end_date_before="2026-12-26")
    assert "start_date_after=2026-12-01T00%3A00%3A00Z" in captured["url"]
    assert "end_date_before=2026-12-26T00%3A00%3A00Z" in captured["url"]


def test_list_charges_offset_input_normalized_to_utc_z(monkeypatch):
    captured = _mock_charges_api(monkeypatch)
    scw_api.list_charges(start_date_after="2026-12-01T02:00:00+01:00")
    assert "start_date_after=2026-12-01T01%3A00%3A00Z" in captured["url"]


def test_list_charges_rfc3339_z_input_unchanged(monkeypatch):
    captured = _mock_charges_api(monkeypatch)
    scw_api.list_charges(start_date_after="2026-12-01T12:30:00Z")
    assert "start_date_after=2026-12-01T12%3A30%3A00Z" in captured["url"]


# ---- list_invoices: server-side invoice_type filter (issue #81 workaround) ----


def test_list_invoices_invoice_type_in_url(monkeypatch):
    import io

    captured = {}

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        captured["url"] = url
        payload = {"invoices": [INVOICE], "total_count": 1}
        return io.BytesIO(json.dumps(payload).encode())

    monkeypatch.setattr(scw_http, "http_open", fake_open)
    out = json.loads(call_tool("list_invoices", {"invoice_type": "credit_note"}, None))
    assert "invoice_type=credit_note" in captured["url"]
    assert out["results"] == [INVOICE]
    assert out["filters"]["invoice_type"] == "credit_note"


def test_list_invoices_invoice_type_invalid():
    with pytest.raises(ValueError, match="periodic, purchase, credit_note"):
        call_tool("list_invoices", {"invoice_type": "monthly"}, None)


def test_list_invoices_invoice_type_untouched_default(monkeypatch):
    import io

    captured = {}

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        captured["url"] = url
        payload = {"invoices": [INVOICE], "total_count": 1}
        return io.BytesIO(json.dumps(payload).encode())

    monkeypatch.setattr(scw_http, "http_open", fake_open)
    json.loads(call_tool("list_invoices", {}, None))
    assert "invoice_type" not in captured["url"]


def test_cap_descriptions_state_encoded_semantics():
    """Review round 2: the schema descriptions drifted from the cap
    semantics (batch 3 measures the base64 WIRE size) - the drift-guard
    family now also pins description TEXT, which the schema guard cannot
    see (it compares properties only)."""
    import json as _json

    from billing.tools import TOOLS

    tools = {t["name"]: t for t in _json.loads(_json.dumps(TOOLS))}
    # pin against the CONSTANT (review round 5): hardcoding "4 MiB" stayed
    # green while a default change would have made description and code
    # drift apart - the exact drift this guard exists to prevent
    expected_pdf = f"{scw_api.MAX_PDF_BYTES_DEFAULT // (1024 * 1024)} MiB"
    expected_csv = f"{scw_api.MAX_CSV_BYTES_DEFAULT // (1024 * 1024)} MiB"
    for name, expected in (
        ("get_invoice_pdf", expected_pdf),
        ("export_invoices", expected_csv),
    ):
        text = _json.dumps(tools[name])
        assert "base64" in text and "WIRE" in text, name
        assert expected in text, (name, expected)


def test_string_list_empty_rejected(monkeypatch):
    """Review round 2: [] is a client mistake, not 'no filter' - silent
    unfiltered results are the worst outcome."""
    monkeypatch.setattr(
        scw_api,
        "list_charges",
        lambda **kw: {"items": [], "total_count": 0, "partial": False},
    )
    with pytest.raises(ValueError, match="non-empty list"):
        call_tool("list_charges", {"resource_ids": []}, None)


def test_cap_misconfiguration_falls_back_to_default(monkeypatch, caplog):
    """Review round 2 + round 5: BILLING_MAX_CSV_BYTES=0 is a
    misconfiguration - the DEFAULT must apply. Boundary proof: the mock
    payload is 24 bytes encoded, above a cap of 20 (a broken config
    would reject it) and far below the 4 MiB default (the fallback
    accepts it) - only the fallback lets this call succeed at all."""
    import base64 as b64

    content = b64.b64encode(b"0123456789abcdef").decode()
    assert len(content) == 24
    _mock_export_api(monkeypatch, body={"content": content})
    monkeypatch.setenv("BILLING_MAX_CSV_BYTES", "0")
    with caplog.at_level("WARNING", logger="billing.scw_api"):
        out = json.loads(call_tool("export_invoices", {}, None))
    assert out["data_text"] == "0123456789abcdef"
    assert "<= 0" in caplog.text and "default" in caplog.text


def test_parse_timestamp_invalid_is_value_error():
    """Review round 2: client-supplied input, ValueError like every
    other input validation - not BillingApiError."""
    with pytest.raises(ValueError, match="not a valid timestamp"):
        scw_api._parse_timestamp("yesterday", "start_date_after")


def test_get_invoice_pdf_cap_governs_encoded_length(monkeypatch):
    """Review round 2: the PDF cap boundary must be tested on the
    ENCODED wire length, mirroring the CSV boundary test - decoded-under
    but encoded-over must be rejected."""
    import base64 as b64

    payload = b"%PDF-12345678901"  # 16 bytes: real PDF magic, under a 20 cap
    content = b64.b64encode(payload).decode()  # 24 chars encoded: over the cap
    _mock_pdf_api(
        monkeypatch,
        ISSUED_INVOICE,
        download_body={"content": content, "content_type": "application/pdf"},
    )
    monkeypatch.setenv("BILLING_MAX_PDF_BYTES", "20")
    with pytest.raises(scw_api.BillingApiError, match="base64-encoded"):
        call_tool("get_invoice_pdf", {"invoice_id": INVOICE["id"]}, None)


def test_bundle_sha_deploy_and_test_workflow_match():
    """Review round 3: deploy.yml claims the bundle SHA "must match the one
    vendored in the test workflow" - the claim was never enforced, and a
    one-sided bump (deploy.yml only) would test against a DIFFERENT scw_mcp
    than what ships. This guard parses both workflow files and pins the
    coupling."""
    import pathlib
    import re

    root = pathlib.Path(__file__).resolve().parent.parent
    deploy = (root / ".github" / "workflows" / "deploy.yml").read_text()
    test = (root / ".github" / "workflows" / "test.yml").read_text()
    match = re.search(r"scaleway-mcp-common@([0-9a-f]{40})", deploy)
    assert match, "deploy.yml: no pinned bundle SHA found"
    sha = match.group(1)
    assert test.count(sha) >= 2, (
        "test.yml must vendor the SAME scw_mcp commit the deploy ships "
        "(fetch line + rev-parse verification)"
    )


def test_version_single_source_of_truth():
    """External review: VERSION lives in the handler AND in pyproject.toml
    - two places that drift apart silently. The test reads pyproject from
    the repo root (CI runs it; the deployed zip does not ship pyproject)
    and pins both to be equal."""
    import pathlib
    import re

    pyproject = pathlib.Path(__file__).resolve().parent.parent / "pyproject.toml"
    match = re.search(r'^version\s*=\s*"([^"]+)"', pyproject.read_text(), re.M)
    assert match, "pyproject.toml has no version line"
    from billing.handler import VERSION

    assert VERSION == match.group(1)


def test_single_tool_outputs_are_compact_json(monkeypatch):
    """External review: get_invoice/get_invoice_pdf/export_invoices used
    json.dumps(indent=2) while the list tools emit compact wrap_result
    envelopes - indentation is pure token overhead and inflates large
    payloads (PDF base64). All outputs are compact now."""
    monkeypatch.setattr(scw_api, "get_invoice", lambda _id: INVOICE)
    raw = call_tool("get_invoice", {"invoice_id": INVOICE["id"]}, None)
    assert "\n" not in raw
    assert raw == json.dumps(INVOICE, ensure_ascii=False)


# ---- deepened readiness: probe, error_kind, cache (issue #74) ----


def test_readiness_probe_auth_error(monkeypatch):
    import io

    from billing.handler import _readiness

    _clear_readiness_cache()

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        raise urllib.error.HTTPError(
            url, 403, "Forbidden", {}, io.BytesIO(b'{"message": "denied"}')
        )

    monkeypatch.setattr(scw_http, "http_open", fake_open)
    out = _readiness()
    assert out["ready"] is False
    assert out["error_kind"] == "auth_error"


def test_readiness_probe_backend_unavailable(monkeypatch):
    from billing.handler import _readiness

    _clear_readiness_cache()

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(scw_http, "http_open", fake_open)
    out = _readiness()
    assert out["ready"] is False
    assert out["error_kind"] == "backend_unavailable"


def test_readiness_probe_api_error(monkeypatch):
    import io

    from billing.handler import _readiness

    _clear_readiness_cache()

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        raise urllib.error.HTTPError(
            url, 422, "Unprocessable", {}, io.BytesIO(b'{"message": "weird"}')
        )

    monkeypatch.setattr(scw_http, "http_open", fake_open)
    out = _readiness()
    assert out["ready"] is False
    assert out["error_kind"] == "api_error"


def test_readiness_cache_one_probe_per_ttl(monkeypatch):
    from billing.handler import _readiness

    _clear_readiness_cache()
    calls = []

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        import io

        calls.append(url)
        return io.BytesIO(json.dumps({"discounts": [], "total_count": 0}).encode())

    monkeypatch.setattr(scw_http, "http_open", fake_open)
    first = _readiness()
    second = _readiness()
    third = _readiness()
    assert first == second == third == {"ready": True}
    assert len(calls) == 1
    assert "/discounts" in calls[0]


def test_readiness_whitespace_secret_counts_as_missing(monkeypatch):
    """External review: a whitespace-only secret passed the presence check
    and failed later in the probe as api_error - it must degrade to the
    helpful missing_secrets state (env() trims the same way)."""
    from billing.handler import _readiness

    _clear_readiness_cache()
    monkeypatch.setenv("BILLING_SECRET_KEY", "   ")
    out = _readiness()
    assert out["ready"] is False
    assert out["missing_secrets"] == ["BILLING_SECRET_KEY"]


def test_readiness_missing_secret_makes_no_api_call(monkeypatch):
    from billing.handler import _readiness

    _clear_readiness_cache()
    calls = []

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        calls.append(url)
        raise AssertionError("probe must not run when a secret is missing")

    monkeypatch.setattr(scw_http, "http_open", fake_open)
    monkeypatch.delenv("BILLING_SECRET_KEY")
    out = _readiness()
    assert out["ready"] is False
    assert out["missing_secrets"] == ["BILLING_SECRET_KEY"]
    assert calls == []


# ---- list_invoices: early stop for the unfiltered case (issue #87) ----


def test_list_invoices_unfiltered_early_stops(monkeypatch):
    import io

    calls = []

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        import urllib.parse as up

        calls.append(up.parse_qs(up.urlparse(url).query).get("page", ["?"])[0])
        page = 100 * [INVOICE]
        return io.BytesIO(json.dumps({"invoices": page, "total_count": 250}).encode())

    monkeypatch.setattr(scw_http, "http_open", fake_open)
    out = json.loads(call_tool("list_invoices", {"limit": 20}, None))
    assert len(calls) == 1
    assert out["total"] == 250
    assert out["truncated"] is True
    assert len(out["results"]) == 20


def test_list_invoices_date_filter_keeps_full_scan(monkeypatch):
    import io

    calls = []

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        import urllib.parse as up

        calls.append(up.parse_qs(up.urlparse(url).query).get("page", ["?"])[0])
        page = 100 * [INVOICE]
        if len(calls) == 2:
            page = [INVOICE]
        return io.BytesIO(json.dumps({"invoices": page, "total_count": 101}).encode())

    monkeypatch.setattr(scw_http, "http_open", fake_open)
    out = json.loads(
        call_tool("list_invoices", {"started_after": "2026-01-01", "limit": 20}, None)
    )
    assert len(calls) == 2
    assert out["total"] == 101
    assert out["truncated"] is True
    assert len(out["results"]) == 20


def test_list_invoices_invoice_type_early_stops_too(monkeypatch):
    import io

    calls = []

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        calls.append(url)
        page = 100 * [INVOICE]
        return io.BytesIO(json.dumps({"invoices": page, "total_count": 250}).encode())

    monkeypatch.setattr(scw_http, "http_open", fake_open)
    json.loads(call_tool("list_invoices", {"invoice_type": "periodic"}, None))
    assert len(calls) == 1


# ---- walk-time guard: no page start that could risk the 60s timeout ----


def test_list_all_walk_time_guard_stops_walk(monkeypatch):
    """Pathological backend latency: after two slow pages (15s and 30s
    elapsed) the walk must STOP instead of starting a page whose worst
    case (PAGE_WORST_S, two retry attempts + backoff) could run past the
    platform's 60s function timeout - the budget alone (30s < 40s) would
    have allowed page 3, whose worst case would end at ~61s."""
    import io

    calls = []
    clock = iter([0.0, 15.0, 30.0])

    def fake_monotonic():
        return next(clock)

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        calls.append(url)
        page = [{"id": f"row-{i}"} for i in range(100)]
        return io.BytesIO(json.dumps({"discounts": page, "total_count": 500}).encode())

    monkeypatch.setattr(scw_api.time, "monotonic", fake_monotonic)
    monkeypatch.setattr(scw_http, "http_open", fake_open)

    out = scw_api._list_all("/discounts", {}, "discounts")

    assert len(calls) == 2
    assert out["partial"] is True
    assert out["total_count"] == 500
    assert len(out["items"]) == 200


def test_list_all_walk_time_guard_allows_safe_pace(monkeypatch):
    """Normal pace: elapsed 5s per page - page 2 start at 5s elapsed has a
    worst case of 5s + PAGE_WORST_S (~36s), safely below the hard limit;
    the walk must continue to the natural end (short page), no partial."""
    import io

    calls = []
    clock = iter([0.0, 5.0, 10.0, 15.0])

    def fake_monotonic():
        return next(clock)

    def fake_open(url, timeout_s, data=None, headers=None, method=None):
        calls.append(url)
        page = [{"id": f"row-{i}"} for i in range(100)]
        if len(calls) == 3:
            page = [{"id": "last"}]
        return io.BytesIO(json.dumps({"discounts": page, "total_count": 201}).encode())

    monkeypatch.setattr(scw_api.time, "monotonic", fake_monotonic)
    monkeypatch.setattr(scw_http, "http_open", fake_open)

    out = scw_api._list_all("/discounts", {}, "discounts")

    assert len(calls) == 3
    assert out["partial"] is False
    assert len(out["items"]) == 201
