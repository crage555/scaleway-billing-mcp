# Security Policy

## Reporting a Vulnerability

If you believe you found a security vulnerability in this MCP server, please do
**not** open a public issue. Use GitHub's private vulnerability reporting:
**Security** tab → **Advisories** → **Report a vulnerability**.

## Scope

In scope:

- the MCP handler and billing client in `billing/`
- the workflow definitions in `.github/workflows/` (secret handling, pinning)
- the `scw_mcp` bundle pin and its usage

Out of scope:

- the Scaleway account / namespace security — secrets live in the Scaleway
  namespace and in GitHub repository secrets, never in this repo
- vulnerabilities in the Scaleway platform or its Billing API — report those
  to Scaleway
- the `scw_mcp` package itself — report those in
  [scaleway-mcp-common](https://github.com/crage555/scaleway-mcp-common); this
  repo only consumes it at a pinned SHA

## Pinning policy (supply chain)

Everything this repo executes or ships is pinned:

- **Reusable deploy workflow**: referenced by **commit SHA**
  (`crage555/scaleway-functions-deploy@6d47a7a…` = v1.6.3, tag kept as
  comment) — never `@main`, never a bare tag (a retargeted tag could change
  what runs with access to the deploy secrets). Bump by resolving the new
  tag to its commit (`git rev-parse <tag>^{commit}`) after reading its
  changes. Secrets flow via the explicit contract only
  (SCW_ACCESS_KEY, SCW_SECRET_KEY, SCW_DEFAULT_PROJECT_ID) — enabled by
  upstream v1.6.4's `workflow_call.secrets` declaration; `secrets: inherit`
  is not used (it forwards every repo secret, a blank check). Since v1.6.2/v1.6.3 the deploy
  logs are **redacted by default** (`log_details: "0"`): no public base URL
  (its random namespace slug is not derivable from serverless.yml), no
  namespace/function IDs — not on the happy path (v1.6.2) and not on
  failure paths (v1.6.3; upstream issues #72/#74). Failed deploy logs are
  safe to share on public repos.
- **`scw_mcp` bundle**: merged into the function zip at a **40-char commit
  SHA** (`bundle: crage555/scaleway-mcp-common@<sha>` in
  `.github/workflows/deploy.yml`). The CI test workflow vendors **exactly
  the same commit**: it fetches the pinned SHA directly (never upstream
  `main`), so tests always run against the version that gets deployed.
  Upstream `main` moving past the pin does **not** fail CI — the pin follows
  **release tags** (resolved to their commit SHA), not `main`; bumps happen
  deliberately, after reviewing the release's diff.
  To upgrade: bump both SHAs (deploy `bundle:` and test workflow fetch) in
  the same commit.
  When bumping to an upstream release tag, resolve the tag to its commit
  first (`git rev-parse <tag>^{commit}`): annotated tags have their own
  object SHA, which is NOT a commit SHA.
- **GitHub Actions**: pinned to commit SHAs (e.g. `actions/checkout@3d3c42e…`).
  Bump only after reviewing the upstream diff.
- **Test tooling**: `requirements-test.txt` installs pytest and ruff with
  `pip install --require-hashes --only-binary=:all:` — a tampered wheel is
  rejected before any code runs.
- **Runtime**: stdlib only — no runtime dependency tree to poison. The
  Scaleway SDK lives only on the CI runner (inside the reusable deploy
  workflow), never in the function zip.

**Never** switch any `uses:` or bundle reference to a branch — a moved tag
should be treated as a compromise indicator.

## Secrets

Secrets never live in this repository. Two layers:

- **GitHub repository secrets** (Settings → Secrets and variables →
  Actions): `SCW_ACCESS_KEY`, `SCW_SECRET_KEY`, `SCW_DEFAULT_PROJECT_ID`
  (optional `SCW_ORGANIZATION_ID`) — credentials of a Scaleway IAM
  **application** (not a user) with the smallest workable scope
  (Serverless Functions manage + BillingReadOnly in this project only).
- **Scaleway namespace secrets** (Console → Namespace → Settings):
  `BILLING_SECRET_KEY` (billing API access of the function),
  `BILLING_ORGANIZATION_ID` (required by the consumption/tax endpoints),
  `MCP_TOKEN_BILLING` (bearer token for the MCP endpoint,
  `openssl rand -hex 32`). The `SCW_` prefix is reserved on the Scaleway
  namespace environment and rejected by the platform — hence the
  non-reserved `BILLING_*` names (deploy-runbook lesson 8).

`GET /health` is public and runs an authenticated readiness probe
(credentials + backend reachability); the amplification is bounded by a
lock-guarded TTL cache — at most one probe per
`BILLING_READINESS_TTL_S` (default 120 s) per instance — on top of the
pre-auth rate limit. The MCP endpoint is public by design (Scaleway Functions privacy `public`);
its protection is the timing-safe Bearer check plus the pre-auth and
post-auth rate limits of the `scw_mcp` gateway — not repo visibility.

## Making this repository public later

Secrets are write-only and never published — even a public repo exposes no
secret values, and fork PRs get no secret access. What changes is who can
*reach* the secrets via a merge to `main`:

- **Sole maintainer**: no additional workflow protection strictly required.
  The maintainer's GitHub account is the single point of failure — protect it
  with 2FA/passkeys and keep PAT scopes minimal.
- **As soon as a second maintainer exists**: add a protected environment
  (`environment: deploy` in the deploy job, Settings → Environments →
  required reviewers). Every deploy then needs explicit approval, so no
  single merge can exfiltrate secrets through a modified workflow.
- If credentials are ever suspected leaked: rotate the IAM application key
  first (Console → IAM → Application → new key, update GitHub + namespace
  secrets), then investigate. Rotation changes no code.

## Supported versions

Only `main` (and release tags, once created) receives security fixes.
