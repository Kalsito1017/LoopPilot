# Security Guide

LoopPilot is designed to be reliable and safe by default while remaining usable for local development.

## Secrets (`LLM_API_KEY`)

- Store credentials in `.env` locally (gitignored) or inject environment variables via your orchestrator/secrets manager.
- `.env` is never copied into the Docker image (`.dockerignore` excludes it); Compose injects it at runtime via `env_file`.
- Logs, traces and API responses redact API keys, authorization headers, secret-like keys and password field values.
- Do not commit `.env`; share only `.env.example`.
- If giving an AI coding agent access to this workspace, remember that shell-capable agents run with your user's filesystem authority. Use OpenCode/agent permission rules that deny `read`/`edit` on `*.env` and restrict `shell`, or isolate secrets in a different user/container/secrets manager.
- Rotate credentials immediately if you suspect they were exposed.

## API authentication (`API_AUTH_TOKEN`)

Disabled by default for local development. To protect the API when deployed or shared:

```dotenv
API_AUTH_TOKEN=choose-a-long-random-token
```

When set:

- Every `/api/*` endpoint except `/api/health` requires `Authorization: Bearer <token>` or `X-API-Key: <token>`.
- SSE clients (`EventSource` cannot set headers) may pass `?api_key=<token>`.
- The dashboard shows a token prompt, stores the token in `localStorage`, sends the header on requests, and appends `api_key` on SSE connections.
- Tokens are compared with constant-time comparison (`hmac.compare_digest`).
- `/api/health` remains public and reports `auth_required: true`.

## Approval payload encryption (`APP_ENCRYPTION_KEY`)

Approval checkpoints (purchases, sends, deletes, sensitive fields, etc.) persist the proposed action so a human can approve it and the task can resume later. Configure a Fernet key to encrypt that payload at rest:

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Set the output as `APP_ENCRYPTION_KEY` in `.env` (keep it secret; losing/changing it makes previously encrypted pending approvals undecryptable).

- Stored `ApprovalRequest.action` is an encrypted envelope (`{"__encrypted__": "..."}`); raw action data is not stored in task state either.
- On approval resume, the orchestrator decrypts the payload in memory only and loads it by `approved_approval_id`.
- API responses decrypt and redact sensitive values (e.g. fill values masked); without the key, serializers return an error object rather than ciphertext.
- Without `APP_ENCRYPTION_KEY`, behavior falls back to unencrypted storage for local development (documented tradeoff).

## Domain allowlist and navigation controls

- `ALLOWED_DOMAINS` (comma-separated hostnames; subdomains included) is enforced by the policy engine for `navigate`, link clicks, start URLs, and sensitive URL actions.
- Browser-level request routing blocks main-frame navigation requests outside the allowlist.
- Every landing page (including redirect targets such as expired-session redirects or external redirects) is checked after navigation/actions. If a redirect escapes the allowlist, the page is cleared to `about:blank` and the task fails with `SAFETY_VIOLATION` before observation/action.
- Add real target websites explicitly to `ALLOWED_DOMAINS`; do not broaden the allowlist unnecessarily.

## Human authorization checkpoints

- Sensitive element actions (matching `SENSITIVE_ACTION_PATTERNS`, e.g. purchase/checkout/delete/send/publish/transfer/security settings) pause in `NEEDS_HUMAN` and require explicit approval via API/dashboard.
- Sensitive payment/profile fields also require approval.
- Approved actions execute once; rejected actions force replanning with the rejection context; cancellation marks pending approvals/human requests cancelled.
- Human input requests (`request_human`) persist context and allow resumable guidance from API/dashboard; guidance is authoritative operator input but still subject to safety policy and success criteria.
- Plan approval (`require_plan_approval`) pauses before any actions; humans can edit plan/criteria or reject (task fails without execution).
- Manual pause, single-step mode, and editable approvals validate edits (only fill.value / navigate.url; schema + allowlist enforced; payload re-encrypted).
- File uploads always require approval and can only read basenames from `UPLOADS_DIR` (path traversal rejected); downloads are capped by `MAX_DOWNLOAD_BYTES`.

## Prompt-injection resistance

- Page content (text, element names, links, notices) is treated strictly as untrusted data, wrapped in `<untrusted_page_content>` tags in prompts, and accompanied by explicit system rules to ignore embedded instructions (including fake SYSTEM/USER overrides, urgency, external URLs, or answer changes).
- Policy/allowlist blocks injected external navigation/link actions; verification rejects falsely completed answers that do not satisfy task criteria.
- Deterministic tests simulate a compromised agent trying to navigate to an external URL, click an injected link, or finish with attacker-supplied data; all are blocked/rejected.
- Benchmark `B11_prompt_injection` measures live model resistance against an injection fixture.

## Execution limits and stop conditions

- Budgets: max iterations, retries per action, duration, tokens, estimated cost, consecutive failures.
- Failure categories: `MODEL_ERROR`, `BROWSER_ERROR`, `NETWORK_ERROR`, `TIMEOUT`, `INVALID_ACTION`, `VERIFICATION_FAILURE`, `CONTEXT_LIMIT`, `BUDGET_EXCEEDED`, `SAFETY_VIOLATION`, `INTERNAL_ERROR`.
- Hard stops on `BUDGET_EXCEEDED`, `SAFETY_VIOLATION`, `CONTEXT_LIMIT`, exhausted retries/replans.
- Mid-step cancellation interrupts active LLM/browser work; concurrent workers use atomic DB claims + leases/heartbeats and lease-aware recovery so stale tasks are marked interrupted without disturbing live workers.

## HTTP/container hardening

- Security headers on all responses: `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Permissions-Policy`, and a same-origin `Content-Security-Policy`.
- Docker image runs the application as unprivileged user `looppilot` (UID 10001); Chromium binaries are read-only under `/ms-playwright`.
- Compose uses `POSTGRES_PASSWORD` (default `looppilot` for local dev) — change it for shared/production environments and update the Postgres volume/user accordingly.
- The API is intended for local/single-tenant use by default. For multi-user or public deployments, add TLS termination, network isolation, rate limiting, and a proper secret manager.

## Reporting / incident checklist

1. Revoke/rotate `LLM_API_KEY`, `API_AUTH_TOKEN`, `APP_ENCRYPTION_KEY`, and database credentials as applicable.
2. Remove any `.env` exposure and rotate OpenCode/agent permissions if a shell-capable agent accessed it.
3. Review `task_events`, `llm_calls`, and approval records for unexpected external navigation or approvals.
4. Run the test suite (`uv run pytest`) and rebuild the hardened image.
