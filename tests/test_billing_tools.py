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


@pytest.fixture(autouse=True)
def _creds(monkeypatch):
    monkeypatch.setenv("SCW_SECRET_KEY", "test-secret-key")
    monkeypatch.setenv("SCW_ORGANIZATION_ID", "22222222-2222-2222-2222-222222222222")
    monkeypatch.setenv("MCP_TOKEN_BILLING", "t" * 40)


def test_list_invoices_envelope(monkeypatch):
    calls = []

    def fake_list(limit, offset, started_after, started_before):
        calls.append((limit, offset, started_after, started_before))
        return {"invoices": [INVOICE], "total_count": 1}

    monkeypatch.setattr(scw_api, "list_invoices", fake_list)
    raw = call_tool("list_invoices", {}, None)
    out = json.loads(raw)
    assert out["total"] == 1
    assert out["truncated"] is False
    assert out["results"] == [INVOICE]
    assert calls == [(20, 0, None, None)]


def test_list_invoices_filters_and_paging(monkeypatch):
    captured = {}

    def fake_list(limit, offset, started_after, started_before):
        captured.update(
            limit=limit, offset=offset, after=started_after, before=started_before
        )
        return {"invoices": [], "total_count": 0}

    monkeypatch.setattr(scw_api, "list_invoices", fake_list)
    call_tool(
        "list_invoices",
        {
            "limit": 5,
            "offset": 10,
            "started_after": "2026-01-01",
            "started_before": "2026-06-30",
        },
        None,
    )
    assert captured == {
        "limit": 5,
        "offset": 10,
        "after": "2026-01-01",
        "before": "2026-06-30",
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


def test_api_list_pagination_slice(monkeypatch):
    """Two pages of 100 are fetched and the offset window sliced locally."""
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
    out = scw_api.list_invoices(limit=10, offset=105)
    assert [inv["id"] for inv in out["invoices"]] == [f"p2-{i}" for i in range(5, 15)]
    assert out["total_count"] == 150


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
    monkeypatch.delenv("SCW_SECRET_KEY")
    with pytest.raises(scw_api.BillingApiError, match="SCW_SECRET_KEY"):
        scw_api.get_invoice(INVOICE["id"])


def test_api_injects_auth_and_filters(monkeypatch):
    seen = {}

    class FakeResp:
        def read(self):
            return b'{"invoices": [], "total_count": 0}'

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_open(url, timeout_s, data=None, headers=None):
        seen["url"] = url
        seen["auth"] = headers["Authorization"]
        return FakeResp()

    monkeypatch.setattr(scw_api, "http_open", fake_open)
    scw_api.list_invoices(limit=10, started_after="2026-01-01")
    assert seen["auth"] == "Bearer test-secret-key"
    assert "started_after=2026-01-01" in seen["url"]
    assert "organization_id=22222222-2222-2222-2222-222222222222" in seen["url"]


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
