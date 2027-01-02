"""Import-time fixture: billing.handler wires lazy_handle at MODULE level
(scw_mcp v2.5.0-rc1 adoption), so load_token("MCP_TOKEN_BILLING") runs at
import - which happens at test COLLECTION, before any test's monkeypatch
can set the variable. A default token here keeps the suite importable;
tests that need no token simply never invoke the gateway. The standalone
handler test sets its own env before exec_module and is unaffected.
Gateway-internal behavior is upstream-tested (tests/test_gateway.py)."""

import os

os.environ.setdefault("MCP_TOKEN_BILLING", "t" * 40)
