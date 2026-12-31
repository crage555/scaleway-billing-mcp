# Deploy runbook — scaleway-billing-mcp

Lessons learned from the phase-1 deployment (2026-12-17). Read this before
setting up a new consumer repo on the same stack.

## Checklist for a new deployment

1. **Scaleway IAM application** with a policy containing:
   - `FunctionsFullAccess` (or `FunctionsManager`) scoped to the project —
     **not** `FunctionsReadOnly`: read rights pass every preflight but
     `update_function` fails with `{"message":"Not authorized"}` (HTTP 403).
   - `BillingReadOnly` (organization level) for the invoice API.
2. **Namespace + function** exist; secrets on the namespace:
   `BILLING_SECRET_KEY`, `BILLING_ORGANIZATION_ID`, `MCP_TOKEN_BILLING`.
   **Env names with the `SCW_`
   prefix are reserved** by Scaleway (SDK-standardized variables such as
   `SCW_SECRET_KEY` or `SCW_DEFAULT_ORGANIZATION_ID` are rejected by the
   namespace environment) — the handler therefore reads `BILLING_SECRET_KEY`
   instead of `SCW_SECRET_KEY`. Invoice queries are unscoped; the IAM key
   already restricts them to its own organization.
3. **GitHub repo secrets**: `SCW_ACCESS_KEY`, `SCW_SECRET_KEY`,
   `SCW_DEFAULT_PROJECT_ID`. (GitHub secrets are unaffected by the
   namespace `SCW_` restriction — they only feed the deploy workflow.)
4. **Deploy workflow** references `scaleway-functions-deploy@<commit-SHA>`
(the tag stays in the trailing comment for legibility — SHA pin, never a
mutable tag ref) and
   bundles the `scaleway-mcp-common` *root* at a SHA-pinned commit (see
   lesson 2 for why NOT `:scw_mcp`).

## Lessons learned

### 1. IAM: preflight green ≠ deploy green
The deploy preflight only exercises *read* calls (list namespaces, validate
key pair, list runtimes). A key with `FunctionsReadOnly` sails through
preflight and then dies at the first `update_function` with HTTP 403
`Not authorized`. Symptom map:

| Symptom | Cause |
| --- | --- |
| 401 `denied_authentication` / `invalid_argument` | credential invalid/malformed (wrong paste, truncated, header variant — see 3) |
| 403 `Not authorized` on GET calls | policy principal/scope wrong |
| 403 `Not authorized` only on PATCH/update | permission set lacks write rights |

### 2. Never bundle a Python *package* via `:subdir` — it flattens to the zip root
`bundle: "owner/repo@<sha>:<subdir>"` merges the **contents** of the subdir
*individually* into the zip root (`build_zip` walks `b["src"]` with paths
relative to the subdir) — a Python package directory does not survive. With
`:scw_mcp` the zip root contained `http.py`, `gateway.py`, `auth.py`, … and no
`scw_mcp/` package: `scw_mcp/http.py` **shadowed the stdlib `http` package**,
so the very first `import http.server` (already at worker boot, via the
runtime's werkzeug) raised `ModuleNotFoundError: No module named
'http.client'; 'http' is not a package` — the deployed function was "ready" but
crashed on every request ("Worker failed to boot", envoy 500).
*(Review round 4: the manual shadow check against a stdlib-name list is
obsolete — `deploy.py` now enforces it itself via `sys.stdlib_module_names`
and fails fast with a clear message. Do not check twice.)*

Correct pattern: bundle the **repo root** (`…@<sha>`, no subdir) so
`scw_mcp/` stays a package, and exclude the consumer's own metadata from
the zip via `package.patterns` (`!LICENSE`, `!README.md`, `!pyproject.toml`, …) —
patterns apply to bundle files as well, so the phase-1 `LICENSE` collision
disappears. Zip then contains exactly `billing/` + `scw_mcp/`.

Rule of thumb: `:subdir` is only safe when the subdir contents are *meant*
to land at the zip root (e.g. a `handlers/` dir) — never for importable
packages. (The stdlib-name shadowing check named here before review round 5
is obsolete — `deploy.py` enforces it via `sys.stdlib_module_names`, see the
note at the top of this lesson.)

### 3. Test with the same auth header as the pipeline — and use it in clients
The Scaleway API accepted `X-Auth-Token: <secret key>` (used by preflight and
SDK) while `Authorization: Bearer <same key>` was rejected with
401 `denied_authentication`. When hand-testing IAM with curl, use
`X-Auth-Token` — a Bearer-based probe can produce misleading 401s. This also
applies to consumer-side API clients: `billing/scw_api.py` authenticates
against `api.scaleway.com` with `X-Auth-Token` (documented upstream in
`scw_mcp.http_client` — renamed from `http` in scaleway-mcp-common v2.3 —
since scaleway-mcp-common@3375f82); `Bearer` is only correct
for the *MCP endpoint* token (`MCP_TOKEN_BILLING`), which is our own gateway,
not Scaleway.

### 4. Secret keys are shown once — rotate by new credential
Scaleway displays a secret key only at creation. If a GitHub secret's value is
suspect (silent paste error), create a *new* API key on the application,
update the GitHub secret, then revoke the old key. Keys of the same application
share all policies; per-key permissions do not exist.

### 5. Manually created functions get MCP_PUBLIC_BASE_URL one deploy later
A function created in the Console has no `domain_name` until its first
deployment, so the deploy that creates/updates it cannot yet set
`MCP_PUBLIC_BASE_URL` from its public domain. The *next* deploy sets it
(existing function-level values are never overwritten). Not fatal — the
gateway falls back to the Host header — but the RFC 9728 metadata URL is
correct only after the second deploy.

### 6. GitHub secrets are write-only
You cannot read a secret back. To identify which principal a repo's deploy key
belongs to, either swap the secret for a known key and re-deploy (behavioral
test), or check the Scaleway audit logs (Cockpit → Audit Logs) which record
the `access_key` of every API call.

### 7. Never use relative imports in the handler module
The Scaleway runtime loads the handler file *by path*, not as a package
member. Relative imports (`from . import …`) then raise "attempted relative
import with no known parent package" at runtime — the deploy reports ready,
but every request fails with "Function Handler does not exist, check that
you provided the right HANDLER parameter". Pytest does not catch this, because
it imports the module properly as a package member. Fix: absolute imports
(`from billing import scw_api`) — they work in both loading modes.
Regression guard: `tests/test_standalone_handler.py` loads the handler the
same way the runtime does.

### 8. Namespace env rejects the reserved `SCW_` prefix
Scaleway reserves `SCW_`-prefixed environment names for its SDKs/CLI
(`SCW_SECRET_KEY`, `SCW_DEFAULT_ORGANIZATION_ID`, …); the Console/namespace
environment refuses to set them manually. Symptom: the secret cannot be
saved on the namespace and the handler reports it as missing at runtime.
Fix: use a non-reserved name (`BILLING_SECRET_KEY` here) and read it
explicitly in the handler — there is no alias the platform accepts. GitHub
repo secrets are unaffected; only the function's namespace env is restricted.

### 9. Consumption/tax endpoints demand an organization_id
The Billing API requires `organization_id` (or `project_id`) on
`GET /consumptions` and `GET /taxes` — unlike `/invoices`, where the IAM
key's own scoping suffices. `list_discounts` does not require it. Since the
namespace env cannot carry the reserved `SCW_ORGANIZATION_ID` name (lesson
8), the handler reads **`BILLING_ORGANIZATION_ID`** (Organization UUID,
Console → organization settings) and sends it as `organization_id`.
`billing_period` (YYYY-MM) is optional on both endpoints; the API defaults
to the current period — `list_discounts` has no period parameter at all.
Fetches follow the single-slicing pattern from issue #15: all pages are
collected, the `limit`/`offset` window is applied exactly once by
`wrap_result`.

### 10. Bound every page loop (60s function timeout, 256 MB)
The function runs with `timeout: 60s` and `memoryLimit: 256`. A page loop
with a 15s per-request timeout can trivially exceed the function budget on
large accounts — the platform then kills the function (client sees 502)
instead of a clean 503. Rule: tools without local filtering stop fetching as
soon as `offset + limit` rows are collected (`needed` in `_list_all`); every
loop additionally honors `FETCH_BUDGET_S` (40s elapsed guard) and
`MAX_TOTAL_ITEMS` (1000-row memory cap). A cut-short fetch returns
`partial: True` and the handler adds an envelope `warnings` entry — never
return silently incomplete data. `total_count` for early-stop tools comes
from the API (true overall total), so `truncated` stays honest.

### 11. Connecting Vibe: OAuth discovery vs. static Bearer
Vibe follows the RFC 9728 fallback (resource = own AS) and fetches the
`.well-known` documents. Historical: the "static Bearer only" AS metadata
(upstream issue #30, `scw_mcp` v1.6) resolved the transport error — but
that was **deliberately reverted** by issue #60: a static-token deploy
serves NO protected-resource metadata at all (`/.well-known/...` answers
404 — see the smoke check below, which describes the current behavior).
Fix on the client side: enforce Bearer authentication manually in the
connector configuration. Verified live 2026-12-18, re-verified after the
tool growth (review round 4): the connector lists all **13 tools**, and
the standalone test pins all 13 by name. `list_consumption` works end to
end.

Smoke checks against the deployed function (no token needed):

```bash
B=https://<ns>-<function>.functions.fnc.fr-par.scw.cloud
curl -s $B/health                                   # 200 {"status": "healthy", "ready": true, ...} — first call runs the readiness probe (one API round-trip)
curl -s $B/server-card                               # 200 — SEP-2127 server card (the discovery surface)
curl -s $B/.well-known/oauth-protected-resource    # 404 — no AS configured (scw_mcp v2.1+: nothing to discover, not a deploy failure)
curl -s -X POST $B/ -d '{}'                        # 401 + WWW-Authenticate: Bearer
curl -s -X POST $B/ -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
```

### 12. Readiness + unavailability wiring
`/health` is only a real smoke check if it verifies configuration — and
since the readiness deepening (issue #74) it does so in two tiers:

- **Env presence** (uncached, zero I/O): missing namespace secret
  (`MCP_TOKEN_BILLING`, `BILLING_SECRET_KEY`, `BILLING_ORGANIZATION_ID`)
  → HTTP 503, `"status": "degraded"`, `missing_secrets` list —
  misconfiguration stays a first-class, deterministic check.
- **Credential + backend probe** (cached): with secrets present, one cheap
  authenticated call (discounts, `page_size=1`) proves the key is valid
  and the Billing API is reachable. A revoked key or Scaleway outage →
  503 with `error_kind` (`auth_error` / `backend_unavailable` /
  `api_error`) — surfaced **before** the first user tool call fails.
  `cached_readiness` bounds the amplification of the public endpoint to
  one real probe per `BILLING_READINESS_TTL_S` (default 120 s) per
  instance; the first `/health` on a cold instance costs one bounded
  API round-trip, subsequent answers come from the cache.

Post-deploy, the Lesson 11 smoke check (`curl /health`) now catches both
misconfiguration and credential/outage problems before the first user
tool call.
Backend unavailability is a **transport condition, not a tool failure**:
`scw_api.SourceUnavailable` (URLError/timeout/OSError, Scaleway 5xx) is
declared via `unavailable_exceptions` → the gateway answers HTTP 503 with
`Retry-After` so clients know to retry later; 4xx from the API stays a
readable tool error (`-32000`). Transient-failure **retries** on idempotent
GETs are handled by `scw_mcp.http.get_with_retry` (upstream issue #41,
shipped in v1.9, adopted in `scw_api._get_json`): one bounded retry on
transient failures (transport errors, HTTP 5xx) with jittered backoff;
4xx — including 429 — raises immediately. Exhausted retries still map to
`SourceUnavailable` → 503 + `Retry-After`.

### 13. Fast-moving upstream + CI vendor drift blocks every PR
The test workflow originally vendored `scw_mcp` from `main` of
`scaleway-mcp-common` and failed when HEAD there differed from the pin —
a deliberate early-warning mechanism, with an operational consequence:
**every** new PR failed CI whenever upstream moved since the last pin bump
(observed three times in a row on 2026-12-19, each time over docs-only
commits). **Policy change (2026-12-19):** the vendor step now fetches
**exactly the pinned commit** (`git fetch --depth 1 origin <sha>`) instead
of cloning main and asserting HEAD == pin. Tests still run against exactly
the version that gets deployed — the security property is unchanged, in
fact deterministic — while upstream main movement no longer blocks
unrelated PRs. Pins are bumped deliberately, after reviewing the upstream
diff (`git rev-parse <tag>^{commit}` first for release tags: annotated
tag objects are not commit SHAs).

### 14. Actions runner network outages look like repo bugs
When a workflow fails with `fatal: unable to access 'https://github.com/'
… Could not connect to server` / HTTP 503 — from `actions/checkout` or the
vendor `git clone` — that is the **GitHub Actions runner network**, not the
repo (observed twice on 2026-12-18: clone exit 128, then checkout 503
across all jobs in a run). Diagnose before touching anything: if the same
clone works locally, retrigger once after ~60s (new empty commit, or
"Re-run jobs" in the Actions UI). Note (review round 4): the drift check
described here before lesson 13's policy change **no longer exists** —
the vendor step fetches the pinned commit directly, so a vendor-step
failure is either the runner network (git connection error) or a moved/
unreachable SHA, never a "drifted HEAD". An infrastructure failure
prints git's connection error.

### 15. Reusable-workflow tag bumps can ship broken dependency locks
Bumping the deploy workflow tag is not just "read the changelog": **v1.6 of
`scaleway-functions-deploy` was unusable** — its `requirements-deploy.txt`
pinned `scaleway==2.15.0` alongside `scaleway-core==2.16.0` (a dependabot
bump merged without the matching `scaleway` bump), so every consumer deploy
died ~16s in at the tooling `pip install` with `ResolutionImpossible`
(observed 2026-12-19 after our PR #30). Diagnosis pattern: a deploy failing
**that fast, in the install step**, with a pip conflict error is an upstream
lock bug, not a consumer problem — check the pinned tag's requirements
before touching your own code. Fixes applied upstream after our issue #68:
`scaleway-core` reverted to 2.15.0 in lockstep, plus a CI gate
(`pip install --dry-run --require-hashes` on the deploy lock) so a broken
lock can no longer reach a release tag; `v1.6.1` was the first healthy tag
carrying the v1.6 hardening (zip-PUT redirect refusal, secret-file
exclusion, stdlib-shadow fail-fast). Rule of thumb: after any deploy-tag
bump, watch the **first** main deploy to completion — it is the real gate.

### 16. Deploy logs leak infrastructure until log_details exists
Public consumer repos make their CI logs world-readable — and the deploy
workflow logged the function's public base URL on every run. The random
namespace slug in that URL is **not derivable from serverless.yml**, so
it is a genuinely non-public detail. Interim measure: delete the deploy
runs (run logs are deletable via UI/API; PR refs are not). Durable fix,
shipped upstream after our issues #72/#74:
- **v1.6.2** — happy path: `log_details` input (default `"0"`) suppresses
  base-URL lines, namespace IDs and function IDs
- **v1.6.3** — failure paths: no API error body dump, no project-wide
  namespace list on "not visible" (count + opt-in hint instead), SDK
  tracebacks redacted to `<uuid>` placeholders unless opted in
Rule of thumb: after a public flip, audit **all** existing run logs (not
just new ones) for identifiers your repo does not already publish — and
treat failed-run output as public too: it is exactly what people paste
when asking for help.

*(Review round 4: lessons 15/16 cover the deploy-tooling history up to
v1.6.3; the repo currently pins **v1.7.0-alpha1** (`980ab70`) — the
alpha was adopted in PR #102 after the empirical allowlist/PyYAML/
validation evaluation. The lessons stay as history; the current pin is
always in `.github/workflows/deploy.yml`.)*
