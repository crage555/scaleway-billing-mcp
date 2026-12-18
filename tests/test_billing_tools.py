"""Tests for the read-only billing tools (backend mocked, stdlib only)."""

from __future__ import annotations

import json
import urllib.error

import pytest

from billing import scw_api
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
    monkeypatch.setenv("MCP_TOKEN_BILLING", "t" * 40)


def test_list_invoices_envelope(monkeypatch):
    calls = []

    def fake_list(started_after=None, started_before=None):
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

    def fake_list(started_after=None, started_before=None):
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

    def fake_open(url, timeout_s, data=None, headers=None):
        assert "page=1" in url or "page=2" in url
        page = 1 if "page=1" in url else 2
        return FakeResp(pages[page])

    monkeypatch.setattr(scw_api, "http_open", fake_open)
    out = scw_api.list_invoices()
    assert len(out["invoices"]) == 150
    assert [inv["id"] for inv in out["invoices"][:100]] == [
        f"p1-{i}" for i in range(100)
    ]
    assert [inv["id"] for inv in out["invoices"][100:]] == [
        f"p2-{i}" for i in range(50)
    ]
    assert out["total_count"] == 150


def _mock_api(invoices, seen=None):
    class FakeResp:
        def read(self):
            return json.dumps(
                {"invoices": invoices, "total_count": len(invoices)}
            ).encode()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_open(url, timeout_s, data=None, headers=None):
        if seen is not None:
            seen["url"] = url
            seen["auth"] = headers["X-Auth-Token"]
        return FakeResp()

    return fake_open


def test_api_date_filter_local_windows(monkeypatch):
    """started_after/started_before filter locally on start_date (inclusive bounds)."""
    invoices = [
        _invoice_on("2026-10-01T00:00:00Z", 1),
        _invoice_on("2026-11-01T00:00:00Z", 2),
        _invoice_on("2026-12-01T00:00:00Z", 3),
    ]
    monkeypatch.setattr(scw_api, "http_open", _mock_api(invoices))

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
    monkeypatch.setattr(scw_api, "http_open", _mock_api([INVOICE]))
    with pytest.raises(scw_api.BillingApiError, match="started_after"):
        scw_api.list_invoices(started_after="not-a-date")


def test_api_date_filter_missing_start_date(monkeypatch):
    monkeypatch.setattr(scw_api, "http_open", _mock_api([{"id": "no-date"}]))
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

    def fake_list(started_after=None, started_before=None):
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

    def fake_open(url, timeout_s, data=None, headers=None):
        raise urllib.error.HTTPError(
            url, 403, "Forbidden", {}, io.BytesIO(b'{"message": "denied"}')
        )

    monkeypatch.setattr(scw_api, "http_open", fake_open)
    with pytest.raises(scw_api.BillingApiError, match="HTTP 403"):
        scw_api.get_invoice(INVOICE["id"])


def test_api_missing_secret(monkeypatch):
    monkeypatch.delenv("BILLING_SECRET_KEY")
    with pytest.raises(scw_api.BillingApiError, match="BILLING_SECRET_KEY"):
        scw_api.get_invoice(INVOICE["id"])


def test_api_injects_auth_no_filter_params(monkeypatch):
    seen = {}
    monkeypatch.setattr(scw_api, "http_open", _mock_api([], seen))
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

    def fake_open(url, timeout_s, data=None, headers=None):
        urls.append(url)
        return FakeResp()

    monkeypatch.setattr(scw_api, "http_open", fake_open)
    scw_api.get_invoice("abc/../../etc")
    assert "abc%2F..%2F..%2Fetc" in urls[0]
