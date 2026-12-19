# scaleway-billing-mcp

Read-only **Scaleway Billing MCP server** (invoices and consumption) as a
Scaleway Serverless
Function — built on [`scw_mcp`](https://github.com/crage555/scaleway-mcp-common)
(stdlib-only, hardened MCP-over-HTTP gateway) and deployed via
[crage555/scaleway-functions-deploy](https://github.com/crage555/scaleway-functions-deploy).

## Tools (read-only)

| Tool | Description |
| --- | --- |
| `list_invoices` | List invoices, newest first; filters `started_after` / `started_before` (YYYY-MM-DD or RFC 3339), paging `limit` (1–100, default 20) / `offset` |
| `get_invoice` | One invoice by UUID incl. details and download URL |
| `list_consumption` | Day-current spend per product for a billing period (`billing_period` YYYY-MM, default: current month) |
| `list_discounts` | Discount balances (free-tier credit / vouchers): `mode`, `value_used`, `value_remaining` |
| `list_taxes` | Consumption taxes (rates and values) per billing period (YYYY-MM, default: current month) |

## Architecture

```
billing/
  tools.py     MCP tool schemas (inputSchema per tool)
  scw_api.py   read-only client for api.scaleway.com/billing/v2beta1
               (TLS 1.2+, cert verification, same-origin redirect protection)
  handler.py   call_tool dispatcher + make_handle wiring
```

- **Gateway**: `scw_mcp.make_handle` — JSON-RPC over HTTP POST, timing-safe
  Bearer auth (`MCP_TOKEN_BILLING`), pre-auth per-IP + per-token rate limits,
  401/405/413/429/503 hygiene, public `GET /health`, RFC 9728
  protected-resource metadata, audit log without plaintext args.
  `/health` reports readiness (HTTP 503 "degraded" + `missing_secrets` when
  a namespace secret is absent); backend unavailability (transport errors,
  Scaleway 5xx) maps to HTTP 503 + `Retry-After` instead of a tool error.
- **Stdlib only** at runtime (Python ≥ 3.11): the package lands directly in
  the function zip; no MCP SDK dependency tree.
- **Backend errors** (`scw_api.BillingApiError`) map to readable JSON-RPC
  `-32000`; `ValueError` (bad arguments) to `isError` results.
- **Transient-failure retry:** every backend GET runs through
  `scw_mcp.http.get_with_retry` (v1.9) — one bounded retry on transport
  errors and HTTP 5xx with jittered backoff; 4xx (incl. 429) raises
  immediately; exhausted retries surface as HTTP 503 + `Retry-After`.
- **Fetch guards** (performance/memory): list tools without local filtering
  (`list_consumption`, `list_discounts`, `list_taxes`) fetch only the pages
  needed for the requested `offset+limit` window; every fetch loop is bounded
  by a 40s budget and a 1000-item cap — a cut-short scan is flagged with a
  `warnings` entry in the response envelope instead of silently lying.
  `list_invoices` scans all pages only when date filters are set (the API
  ignores them; filtering is local).

## Response envelope

Every `list_*` tool returns the same envelope (JSON string):

```json
{
  "total": 42,
  "offset": 0,
  "truncated": true,
  "results": [/* rows */],
  "filters": {"limit": 20, "offset": 0},
  "warnings": ["partial result: item cap (1000) or fetch budget (40s) reached ..."]
}
```

- `total` — overall number of matching rows (API total for the unfiltered
  tools, filtered count for `list_invoices`); page with `offset` for more
- `truncated` — `total > offset + limit`, i.e. more rows exist beyond this
  window
- `filters` — echo of the paging/filter parameters as applied
- `warnings` — only present when a fetch was cut short (item cap or budget);
  results are then partial and marked as such

Example tool call (JSON-RPC over HTTP POST, `Authorization: Bearer <token>`):

```json
{"jsonrpc": "2.0", "id": 1, "method": "tools/call",
 "params": {"name": "list_consumption", "arguments": {"limit": 5}}}
```

## Connecting a client (Vibe)

- Endpoint: the function's public domain
  (`https://<ns>-<function>.functions.fnc.fr-par.scw.cloud`)
- Auth: static Bearer token (`MCP_TOKEN_BILLING` namespace secret) sent as
  `Authorization: Bearer <token>`
- The gateway serves RFC 9728/8414 discovery documents
  (`/.well-known/oauth-protected-resource`, `/.well-known/oauth-authorization-server`)
  for OAuth-discovering clients; they signal "static Bearer only". Vibe's
  automatic auth negotiation may still fail on these — enforce Bearer auth
  manually in the connector configuration (observed 2026-12-18).

## Deployment

`serverless.yml` is the declarative single source (namespace
`ns-billing-mcp`, function `fct-billing-mcp`, python314, fr-par). The function
zip ships exactly `billing/` + `scw_mcp/` — all repo metadata (LICENSE,
pyproject, test tooling, docs) is excluded via `package.patterns`.

Namespace secrets (Scaleway Console → namespace → Settings):

- `BILLING_SECRET_KEY` — secret key for the Billing API (BillingReadOnly).
  **Names with the `SCW_` prefix are reserved** by Scaleway (SDK-standardized
  variables like `SCW_SECRET_KEY` / `SCW_DEFAULT_ORGANIZATION_ID` are rejected
  by the namespace environment), hence the non-reserved name.
- `BILLING_ORGANIZATION_ID` — your Organization UUID; required by the
  consumption and tax endpoints (the API demands organization_id or
  project_id for those).
- `MCP_TOKEN_BILLING` — bearer token (`openssl rand -hex 32`)

Invoice queries are unscoped: the IAM key (BillingReadOnly) already restricts
access to its own organization. Optional organization/project scoping was
removed for now to keep the happy path minimal.

Repository secrets for the deploy workflow: `SCW_ACCESS_KEY`, `SCW_SECRET_KEY`,
`SCW_DEFAULT_PROJECT_ID`. The IAM application behind them needs
**`FunctionsFullAccess`** (scoped to the project) — read-only sets pass every
preflight but fail at `update_function` with 403.

Push to `main` triggers `.github/workflows/deploy.yml`
(reusable workflow pinned to `v1.6.1`; `bundle:` merges the
`scaleway-mcp-common` root at a SHA-pinned commit, keeping `scw_mcp/` intact
as a package — `package.patterns` exclude this repo's metadata from the zip,
so nothing collides). Setup steps, troubleshooting and lessons learned:
[docs/deploy-runbook.md](docs/deploy-runbook.md).

**Known future optimization:** `scw_mcp` v1.8 ships `fetch_many`, a keep-alive
session for sequential GETs (one TLS handshake per flow instead of one per
request). The page loops in `scw_api._list_all` still use per-request
`http_open`; adopting `fetch_many` would cut N-1 handshakes per multi-page
tool call — worth doing once multi-page responses are the norm.

## Development

```bash
pip install --require-hashes --only-binary=:all: -r requirements-test.txt
ruff check billing tests && ruff format --check billing tests
python3 -m pytest tests/ -q
```

Tests run stdlib-only against a mocked Billing API. CI vendors `scw_mcp` at
the pinned SHA (see `.github/workflows/test.yml`).

## Security

Everything executed or shipped is pinned end to end — see [SECURITY.md](SECURITY.md):

- deploy workflow by tag (`scaleway-functions-deploy@v1.6.1`), `scw_mcp` by
  commit SHA (deploy bundle **and** CI vendor check fail on drift), actions by
  commit SHA, test tooling by sha256 (`--require-hashes`)
- no runtime dependencies (stdlib only); secrets only in GitHub repo secrets
  and the Scaleway namespace — never in the repo
- endpoint protection comes from the `scw_mcp` gateway (timing-safe Bearer,
  pre-auth/per-token rate limits), not from repo visibility — making this repo
  public later is safe; add a protected deploy environment as soon as a second
  maintainer has merge access

## Trademarks

Scaleway is a trademark of Scaleway SAS. This project is not affiliated with,
endorsed, or sponsored by Scaleway. "Scaleway" is used descriptively to indicate
that this project targets the Scaleway API and Scaleway Serverless Functions.
