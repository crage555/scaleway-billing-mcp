"""Regression: the handler module must import standalone (Scaleway runtime).

The Scaleway runtime loads the handler file by path, not as a package member.
Relative imports (``from . import …`) therefore break at runtime
("attempted relative import with no known parent package" ->
"Function Handler does not exist") while pytest passes, because pytest
imports billing.handler as a proper package member. This test reproduces
the runtime's loading mode and must stay green. stdlib only.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
HANDLER_FILE = REPO_ROOT / "billing" / "handler.py"


def test_handler_imports_standalone(tmp_path, monkeypatch):
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    for var in ("BILLING_SECRET_KEY", "MCP_TOKEN_BILLING"):
        monkeypatch.setenv(var, "test-" + var.lower())
    spec = importlib.util.spec_from_file_location("standalone_handler", HANDLER_FILE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert callable(mod.handle)
    names = {t["name"] for t in mod.TOOLS}
    assert names == {
        "list_invoices",
        "get_invoice",
        "get_invoice_pdf",
        "export_invoices",
        "list_invoice_lines",
        "list_discount_lines",
        "list_consumption",
        "list_discounts",
        "list_taxes",
        "list_charges",
        "list_budgets",
        "list_budget_alerts",
        "list_catalog_prices",
    }
