---
name: verify
description: How to drive each runnable Agent Middleware API surface locally and capture what it returns, without treating the test suite as evidence.
---

# Verify a change in this repo

Do not run the test suite as evidence. Drive the matching surface below and capture what it returns. Pick every section whose paths you changed. When more than one applies, drive each.

## API / trust plane (changes under `app/`)

`scripts/quickstart.py` boots the real API on loopback with one governed tool, `partner.notes.write` (2 credits per call, `text` up to 2000 chars). Walkthrough: `docs/quickstart.md`.

1. Start it from the checkout under test, on a private port and a scratch state dir under `data/` (it blocks, so background it). `--reset` refuses paths outside the repo's `data/` tree:
   `uv run --with-requirements requirements-dev.txt python scripts/quickstart.py --port 8765 --state-dir data/verify-scratch --reset`
   Or: `QUICKSTART_ARGS="--port 8765 --state-dir data/verify-scratch --reset" make quickstart`
2. Ready when `GET http://127.0.0.1:8765/.well-known/agent.json` answers 200 (about 8 seconds). Banner line: `[quickstart] Trust plane is up: http://127.0.0.1:8765`.
3. `POST /v1/dev-keys/self-provision` with `{"agent_id": "..."}` returns `api_key`, `wallet_id`, `key_id` (1000 synthetic dev credits). Empty body also works.
4. `POST /v1/permits` (headers `X-API-Key`, `Idempotency-Key`) with `issuer_wallet_id` and `subject_wallet_id` (both required, both the `wallet_id` from step 3), `subject_key_id` (the `key_id` from step 3), `allowed_tools: ["partner.notes.write"]`, `scopes: ["tool:partner.notes.write:invoke", "billing:charge"]`, `max_credits`, `expires_at` (ISO 8601). Without the two wallet fields it answers 422.
5. Call the tool on any of three routes:
   - `POST /mcp/messages`: JSON-RPC `tools/call`, `params.mcpContext` = `{wallet_id, permit_id, idempotency_key}`.
   - `POST /mcp`: same body, and the header `Accept: application/json, text/event-stream` is required (406 without it).
   - `POST /mcp/tools/partner.notes.write/invoke`: REST, body needs `name`, `arguments`, `mcpContext`. Prefer putting the idempotency key only in `mcpContext` for this route.
6. Evidence that a call was charged or not: `GET /v1/billing/ledger/{wallet_id}` (newest entry first) and `GET /v1/receipts?wallet_id=...` with the same wallet-scoped key. Offline-verify a portable receipt with the Python SDK section below.
7. Optional one-command drive of the full loop against an already-running quickstart server:
   `uv run --with-requirements requirements-dev.txt python scripts/live_loop_proof.py --api-url http://127.0.0.1:8765`
   Expect exit 0 and a partner handoff under `data/live-loop-proof/` (receipt + denial bundles, `trust-keys.json`, `VERIFY.md`).

Gotchas:
- Strict trust mode is on. Governed calls need a signed permit and an idempotency key.
- The server binds loopback only because self-serve key minting is enabled. Production-like deployments refuse these flags.
- Raw `uvicorn app.main:app` without `TRUST_SIGNING_PRIVATE_KEY_B64` fails with `SigningKeyError: trust_signing_private_key_required`. Prefer `scripts/quickstart.py`.
- Stopping `quickstart.py` may leave a uvicorn child. Kill both and check the port is closed.
- The dogfood tool writes `data/dogfood_partner_notes.jsonl` under the working directory (gitignored). `--reset` clears the state dir and that notes file.

## Python SDK (changes under `b2a_sdk/`)

Offline receipt verification (the SDK's shipped verifier surface):

```bash
PYTHONPATH=b2a_sdk/src uv run --with-requirements requirements.txt \
  python -m b2a_sdk.verify_cli \
  --bundle site/proof/receipt.json \
  --keys site/proof/trust-keys.json
```

Expect exit 0 and a `VERIFIED` line naming the receipt (`rcpt-...`). `b2a-verify-receipt` is the same entry point when the package is installed editable with the `verify` extra (`pip install -e './b2a_sdk[verify]'`).

Against a live quickstart server, fetch a portable bundle and keys first (see `docs/quickstart.md` step 8), then point `--bundle` / `--keys` at those files. Forge one signed field and expect exit 1 (`INVALID`).

Package import smoke (no network):

```bash
PYTHONPATH=b2a_sdk/src uv run --with-requirements requirements.txt \
  python -c 'from b2a_sdk.receipt_verifier import verify_bundle; print(verify_bundle.__name__)'
```

## AWI SDK (changes under `awi_sdk/`)

Not pip-installable from this tree (no `awi_sdk/python/pyproject.toml`). Drive from a checkout (`httpx` is required by the client):

```bash
PYTHONPATH=awi_sdk/python uv run --with httpx \
  python -c 'from awi_sdk import AWIClient, AWIClientConfig; print(AWIClient.__name__, AWIClientConfig.__name__)'
```

Expect `AWIClient AWIClientConfig`. For TypeScript under `awi_sdk/typescript/`, `(cd awi_sdk/typescript && npm install && npm test)` only when that package's scripts changed; prefer importing a public export over treating the suite as evidence.

## Site (changes under `site/`)

Static marketing and proof surface. Build and drive the published standalone verifier; do not treat the Node suites as evidence.

1. Build into a scratch directory. Supply accountable launch contacts from the caller's environment (do not invent them; `site/README.md` requires a real accountable name and a monitored email):

```bash
PUBLIC_DISPLAY_NAME="${PUBLIC_DISPLAY_NAME:?set accountable public person or entity}" \
PUBLIC_CONTACT_EMAIL="${PUBLIC_CONTACT_EMAIL:?set monitored email}" \
python3 site/build_site.py --output <scratch>/dist
```

Confirm `<scratch>/dist/index.html` exists. The builder refuses missing launch contacts.

2. Drive the published proof verifier that the site documents (needs `cryptography`):

```bash
python3 site/proof/verify_receipt.py \
  --bundle site/proof/receipt.json \
  --keys site/proof/trust-keys.json \
  --expect-issuer https://api.thisisatest.tech
```

Expect exit 0 and a `VERIFIED` line. This script imports nothing from `app/` or `b2a_sdk/`.

Optional local preview (not required as evidence): `python3 -m http.server 8765 --directory <scratch>/dist`, then open `http://127.0.0.1:8765/`.

When the governed-loop transcript the homepage renders changes, also run `make site-transcript-check` (or regenerate with `make site-transcript`).

## Migrations (changes under `migrations/`)

Confirm a single Alembic head before and after migration work:

```bash
uv run --with-requirements requirements-dev.txt alembic heads
```

Expect one revision id. Applying migrations needs a real `DATABASE_URL` and is an operator step (`alembic upgrade head`); do not point a migration proof at a shared or production database. See `docs/partner-first-tool-runbook.md` and `docs/human-onboarding.md`.

## Wrappers (changes under `wrappers/`)

Each wrapper is source-only. Install or path it next to the checkout SDK, then drive a public entry that does not need an LLM vendor key. For changes that alter the governed call path, also start the API quickstart and invoke through the wrapper against that server.

```bash
PYTHONPATH=wrappers/openai-agent-middleware/src:b2a_sdk/src \
  uv run --with-requirements requirements.txt \
  python -c 'from openai_b2a import GovernedToolRunner; print(GovernedToolRunner.__name__)'
```

Swap the package path and import for the wrapper you changed (`langchain_b2a`, `crewai_b2a`, `autogen_b2a`). Expect the class or module name printed. Prefer the wrapper README for any live HTTP example against quickstart.

## Examples (changes under `examples/`)

Examples are source-level demos, not the supported design-partner path. Prefer `make quickstart` + `docs/quickstart.md` for a real loop. For a changed example script that runs without a live server, execute it under `PYTHONPATH=b2a_sdk/src` with `uv run --with-requirements requirements.txt python examples/<script>.py` and capture its stdout. Scripts that need a running API must target the quickstart server from the API section.

## Integrations (changes under `integrations/`)

`integrations/cursor-plugin-agent-middleware` is packaging/metadata for the Cursor plugin. Drive whatever install or manifest check that package documents; there is no separate runtime server here. For governed-call behavior changes, verify through the API quickstart section instead.

## Docs, scripts, and CI-adjacent checks (no live product surface)

When the change is docs, skills, PR templates, or check scripts only:

```bash
python3 scripts/check_doc_references.py
python3 scripts/run_correction_checks.py
```

Expect `Doc references OK` and a report-only correction summary with exit 0. OpenAPI / sim inventory drift (when those artifacts change): `python3 scripts/export_openapi.py --check` and `python3 scripts/generate_sim_inventory.py --check`.

## No runtime surface

Tests only, docs only, and CI-only changes: report SKIP with the reason, and still attach real command output for a check you did run (for example `scripts/check_doc_references.py` or `scripts/run_correction_checks.py`). This repo has no `scripts/correction_loop/evidence.py`; paste the commands and their stdout/stderr under the PR `## Verification` / `## Validation` sections. Prose alone is not evidence.
