# scaleway-billing-mcp

Read-only **Scaleway Billing MCP server** (invoices, consumption, discounts,
taxes) as a Scaleway Serverless Function — built on
[`scw_mcp`](https://github.com/crage555/scaleway-mcp-common) (stdlib-only,
hardened MCP-over-HTTP gateway) and deployed via
[crage555/scaleway-functions-deploy](https://github.com/crage555/scaleway-functions-deploy).

## Positioning (market comparison, Dec 2026)

To our knowledge this is the only Billing MCP for Scaleway: as of
December 2026 there is no official or community equivalent — Scaleway
documents only a tutorial for self-deploying arbitrary MCP servers on
Serverless Containers. Benchmarked against the hyperscaler billing
MCPs (awslabs *Billing and Cost Management MCP* for AWS, Azure MCP +
ARM MCP cost-management toolsets, GCP *Cloud Billing MCP*), it is ahead
on the invoice/document level, which none of them expose:

| Capability | This server | AWS BCM MCP | Azure MCP/ARM | GCP Cloud Billing MCP |
| --- | :---: | :---: | :---: | :---: |
| Invoices (list/details) | ✅ | ➖ | ➖ | ➖ (account admin only) |
| Invoice PDF (Base64) | ✅ | ➖ | ➖ | ➖ |
| Invoice line items | ✅ | via Cost Explorer | via cost queries | ➖ |
| Discount lines | ✅ | via Savings Plans/RI | ➖ | ➖ |
| Consumption (current month) | ✅ | ✅ | ✅ | ➖ |
| Per-resource charges, any window | ✅ | ✅ | ✅ | ➖ (preview) |
| Taxes | ✅ | ➖ | ➖ | ➖ |
| Budgets + alerts | ✅ (read-only) | ✅ | ✅ | ➖ |
| CSV export | ✅ | ➖ | ➖ | ➖ |
| Catalog prices | ✅ | ✅ | ✅ | ✅ |
| Forecasts | ➖ | ✅ | announced | ➖ |
| Anomaly detection | ➖ | ✅ | ➖ | ➖ |
| Optimization recommendations | ➖ | ✅ | announced | ✅ (preview) |
| Natural-language layer | ➖ | ✅ | ✅ | ✅ (preview) |

It already builds on Scaleway's newest Billing `v2beta1` endpoints
(invoice lines / discount lines, added Nov 2026). The remaining gap
versus AWS is the FinOps optimization layer (forecasts, anomaly
detection, recommendations) — pending corresponding Scaleway APIs.

Sources (checked 2026-12-30):
<https://www.scaleway.com/en/docs/tutorials/deploy-remote-mcp-server-on-serverless-containers/>
<https://awslabs.github.io/mcp/servers/billing-cost-management-mcp-server>
<https://learn.microsoft.com/en-us/azure/developer/azure-mcp-server/tools/azure-pricing>
<https://techcommunity.microsoft.com/blog/FinOpsBlog/introducing-cost-management-and-pricing-toolsets-in-azure-resource-manager-mcp-s/4530710>
<https://docs.cloud.google.com/billing/docs/reference/mcp>
<https://docs.cloud.google.com/cloud-assist/reference/mcp/tools_list/optimize_costs>

## Quickstart (using the server)

1. **Endpoint**: `https://<namespace>-<function>.functions.fnc.fr-par.scw.cloud`
2. **Auth**: static Bearer token in the `Authorization` header
   (`MCP_TOKEN_BILLING` namespace secret — ask the operator for the token)
3. **Discover tools**: JSON-RPC `tools/list` — then call any tool via
   `tools/call`:

```json
{"jsonrpc": "2.0", "id": 1, "method": "tools/call",
 "params": {"name": "list_consumption", "arguments": {"limit": 5}}}
```

4. **Health check** (no token): `GET /health` → `200`
   `{"status": "healthy", "ready": true, ...}`. Two tiers: a missing
   namespace secret yields `503` with a `missing_secrets` list
   (misconfiguration, uncached); with secrets present a cached authenticated
   probe (discounts, page_size=1) proves key validity and Billing-API
   reachability — `503` with `error_kind` (`auth_error`/`backend_unavailable`/
   `api_error`) surfaces a revoked key or a Scaleway outage before the
   first real tool call. Probe cadence: at most one real call per
   `BILLING_READINESS_TTL_S` (default 120 s) per instance; the first
   /health on a cold instance costs one bounded API round-trip.

Typical questions this server answers:

- *What has this month cost so far?* → `list_consumption` (no arguments:
  current month, day-current values per product)
- *What was last month's invoice?* → `list_invoices` / `get_invoice`
- *How much free-tier credit is left?* → `list_discounts`
- *Which tax rates apply?* → `list_taxes`

## Tools (read-only)

| Tool | Arguments | Returns |
| --- | --- | --- |
| `list_invoices` | `started_after` / `started_before` (YYYY-MM-DD or RFC 3339, inclusive, applied locally — the Billing API ignores these), `invoice_type` (`periodic`/`purchase`/`credit_note`, applied server-side), `limit` 1–100 (default 20), `offset` | Invoices, newest first |
| `get_invoice` | `invoice_id` (UUID from `list_invoices`) | One invoice incl. line-item details and download URL |
| `get_invoice_pdf` | `invoice_id` (UUID) | Issued invoice as PDF, Base64 (`data_base64`, `size_bytes`, `mime_type`) for agent-side file delivery; voided invoices get a readable error; payload capped at 4 MiB base64-encoded — the wire size, not the decoded size (`BILLING_MAX_PDF_BYTES`) |
| `export_invoices` | optional: `billing_period_start_after`/`_before` (YYYY-MM-DD), `invoice_type` (`periodic`/`purchase`/`credit_note`) | Invoices as standard CSV export, inline as text (`data_text`, `size_bytes`, `mime_type`) for agent-side file delivery; filters applied server-side; payload capped at 4 MiB base64-encoded — the wire size, not the decoded size (`BILLING_MAX_CSV_BYTES`) |
| `list_invoice_lines` | `invoice_id` (required), `limit`/`offset` | All line items of one invoice (per-product breakdown for chargeback) — the invoice header does not embed lines; standard list envelope |
| `list_discount_lines` | `invoice_id` (required), `limit`/`offset` | Discount lines of one invoice — where credits were applied on that invoice (vs. `list_discounts` = current org-wide balances) |
| `list_consumption` | `billing_period` YYYY-MM (default: current month), `limit`/`offset` | Day-current spend per product/SKU for the period |
| `list_discounts` | `limit`/`offset` | Discount balances (free-tier credit / vouchers): `mode`, `value_used`, `value_remaining` |
| `list_taxes` | `billing_period` YYYY-MM (default: current month), `limit`/`offset` | Tax rates and values per period |
| `list_charges` | `start_date_after`/`end_date_before` (RFC 3339 or YYYY-MM-DD, inclusive), `resource_ids`, `skus`, `invoice_ids` (all three server-side, SDK param forms, plus a local safety net: with any of them set, `total` is the filtered count), `clamp_to_time_range`, `limit`/`offset` | Raw per-resource consumption charges (FinOps) — which resource drives a cost line, for any time window |
| `list_budgets` | `limit`/`offset` | Billing budgets: consumption limit per month, enabled flag, scope — incl. inlined alerts (read-only; configure budgets in the Console) |
| `list_budget_alerts` | `budget_id` (optional), `limit`/`offset` | Flat view of budget alerts (threshold, notifications, `budget_id`/`budget_name`), flattened client-side — the API has no list-alerts endpoint |
| `list_catalog_prices` | Exactly one locality: `global_catalog` / `region` / `zone` / `datacenter`; optional `product_types`, `status` (list; short forms `ga`/`beta`/`eol` mapped to long forms), `limit`/`offset` | Retail list prices per product/SKU (public Product Catalog) — "what would X cost?"; gross prices, no free-tier credits |

All arguments are strictly validated (`additionalProperties: false` on every
schema) — bad values come back as `isError` results with a readable message,
never as a 500.

## Rate limits & bulk operation

Two independent throttles stack in practice (observed 2026-12-21, extensive
live testing) — plan bulk workloads around both:

1. **Scaleway upstream API:** parallel bursts (≈4+ simultaneous calls) get
   HTTP 429, most observably on the Product Catalog API. The server passes
   the upstream `Retry-After` header through in the `-32000` error message
   ("... retry after Ns") — use it to plan the backoff. The server
   deliberately does **not** retry 429 in-call: pacing is client-owned.
2. **Gateway (Vibe connectors):** an additional ~60s window per connector.
   Its 429 payload carries `resetAt`/`windowSeconds`, but the effective
   quota is **not documented platform-side** (`quota: null`) — trial and
   error; treat the first gateway 429 as the batch limit signal.

**Batching recommendation:** sequential calls (never parallel bursts),
batches of 6–10, fail fast on the first 429, pause between batches and
respect `Retry-After`/`resetAt`. For full catalog scans mind the sizes:
global ≈1877 SKUs, region fr-par ≈439, zone fr-par-1 ≈475 — page through
with `limit`/`offset` instead of one giant request.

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
  tools; filtered count for `list_invoices` date filters and for
  `list_charges` with `skus`/`resource_ids`/`invoice_ids` — the safety-net
  filters walk the full result and count matches); page with `offset` for more
- `truncated` — `total > offset + limit`, i.e. more rows exist beyond this
  window
- `filters` — echo of the paging/filter parameters as applied
- `warnings` — present when a fetch was cut short (item cap or budget;
  results are then partial and marked as such) or when an envelope hint
  applies (e.g. zonal product_types on a region/global locality) — both
  surface together when both apply

## Behavior under load and failures

As a consumer you can rely on:

- **Auth**: `401` + `WWW-Authenticate: Bearer` on wrong/missing tokens —
  do not retry with the same token; the gateway is timing-safe and rate-limits
  per token (60/min) and per client IP pre-auth (120/min); `429` carries
  `Retry-After`
- **Transient backend failures**: retried once automatically (transport
  errors, Scaleway 5xx); if they persist you get `503` + `Retry-After` —
  wait and retry, it is not a tool error
- **API errors** (4xx from Scaleway, e.g. permissions): readable JSON-RPC
  `-32000` errors — fixing them is a configuration matter, not a retry
  candidate
- **Oversized/abusive requests**: `413` (body > 5.5 MiB), `400` (malformed
  JSON, protocol-version mismatch), `405` — the gateway enforces these
  before any backend call
- **Never silently incomplete**: if the internal fetch budget (40s) or item
  cap (1000) cuts a scan short, the envelope `warnings` say so

## Connecting a client (Vibe)

- Endpoint and Bearer auth as above.
- Discovery (scw_mcp v2.1/v2.2 hardening line): the SEP-2127 **server
  card** at `/server-card` (plus legacy well-known homes) is the only
  public discovery surface — it identifies the server and its remotes so
  platform authenticators classify the static Bearer correctly. The
  OAuth endpoints (`/.well-known/oauth-protected-resource`,
  `/.well-known/oauth-authorization-server` and any other
  `.well-known/*`) answer **404**: with no authorization server
  configured there is nothing to discover, and pseudo-documents used to
  derail auth auto-detection. If a client still fails to settle on
  Bearer, **enforce it manually** in the connector configuration.

## Deployment (operator)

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
access to its own organization.

Repository secrets for the deploy workflow: `SCW_ACCESS_KEY`, `SCW_SECRET_KEY`,
`SCW_DEFAULT_PROJECT_ID`. The IAM application behind them needs
**`FunctionsFullAccess`** (scoped to the project) — read-only sets pass every
preflight but fail at `update_function` with 403.

Push to `main` triggers `.github/workflows/deploy.yml`
(reusable workflow pinned by commit SHA — v1.7.0-alpha1, secrets via the
explicit three-secret contract, no `secrets: inherit` — `bundle:` merges the
`scaleway-mcp-common` root at a SHA-pinned commit — currently the
**v2.4.0 tag commit** (release tags deliberately, not upstream `main`).
The v2.4 line: the additive request core (`request()` with pluggable
retry policies, `request_json()` over it — issue #97; unused here so
far, our `_get_json` transport stays on `get_with_retry`), on top of
the v2.3.0 line (http_client rename, scheme choke point, Host-header
validation, JSON-safe /health, anti-forging audit, review rounds 2+3).
The v2.3 line: `http.py` renamed to `http_client.py` (stdlib `http`
collision, issue #82; the deprecation shim is not used here — imports
and the test transport mocks point at `http_client` directly),
`install_hardened_opener()` opt-in (not needed here: all outbound
traffic already runs through the hardened `http_open`), scheme choke
point, Host-header charset validation, `params.limit` cap, a JSON-safe
`/health` (non-JSON readiness values are stringified instead of
risking a raw platform 500), anti-forging audit line and
robustness/consistency fixes from review rounds 2+3.
`package.patterns` exclude this repo's metadata from the zip, so nothing
collides. Setup steps, troubleshooting and 15 lessons learned:
[docs/deploy-runbook.md](docs/deploy-runbook.md).

**Known future optimization:** `scw_mcp` ships `fetch_many`, a keep-alive
session for sequential GETs (one TLS handshake per flow instead of one per
request). The page loops in `scw_api._list_all` still use per-request
`http_open` (wrapped in `get_with_retry`); adopting `fetch_many` would cut
N-1 handshakes per multi-page tool call — worth doing once multi-page
responses are the norm.

## Architecture

```
billing/
  tools.py     MCP tool schemas (inputSchema per tool)
  scw_api.py   read-only client for api.scaleway.com/billing/v2beta1
               (TLS 1.2+, cert verification, same-origin redirect protection,
               get_with_retry on every GET, fetch budget + item cap)
  handler.py   call_tool dispatcher + make_handle wiring (readiness,
               unavailable_exceptions -> 503)
```

- **Gateway**: `scw_mcp.make_handle` (scw_mcp v2.5.0-alpha.1) — JSON-RPC over HTTP POST,
  timing-safe Bearer auth, pre-auth per-IP (X-Real-IP trust model) +
  per-token rate limits, 401/405/413/429/503 hygiene, public `GET /health`
  with readiness, RFC 9728/8414 discovery, audit log without plaintext args
- **Stdlib only** at runtime (Python 3.14, the deployed Function runtime): the package lands directly in
  the function zip; no MCP SDK dependency tree

## Development

```bash
pip install --require-hashes --only-binary=:all: -r requirements-test.txt
ruff check billing tests && ruff format --check billing tests
python3 -m pytest tests/ -q
```

Tests run stdlib-only against a mocked Billing API. CI vendors `scw_mcp`
by **fetching the pinned commit SHA directly** (see
`.github/workflows/test.yml`), so tests always run against exactly the
version that gets deployed.

## Security

Everything executed or shipped is pinned end to end — see
[SECURITY.md](SECURITY.md):

- deploy workflow by commit SHA (v1.7.0-alpha1 resolved at bump time) with the
  explicit three-secret contract — no `secrets: inherit`; `scw_mcp` by
  commit SHA of the reviewed release tag (deploy bundle **and** CI fetch),
  actions by commit SHA, test tooling by sha256 (`--require-hashes`)
- no runtime dependencies (stdlib only); secrets only in GitHub repo secrets
  and the Scaleway namespace — never in the repo
- endpoint protection comes from the `scw_mcp` gateway (timing-safe Bearer,
  pre-auth/per-token rate limits), not from repo visibility — making this repo
  public later is safe; add a protected deploy environment as soon as a second
  maintainer has merge access

## Trademarks

Scaleway is a trademark of Scaleway SAS. This project is not affiliated with,
endorsed by, or sponsored by Scaleway. "Scaleway" is used descriptively to indicate
that this project targets the Scaleway API and Scaleway Serverless Functions.
