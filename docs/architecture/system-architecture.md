# System architecture

## Purpose and implementation status

CodexForge is an independent developer tool powered by OpenAI APIs. It is intentionally approval-first: analysis, patch generation, and GitHub delivery are distinct stages with server-enforced human decisions. It is not an official OpenAI product, and it never automatically merges, deploys, rotates credentials, changes infrastructure, or executes model-generated shell text.

The current codebase implements the approval-first workflow end to end with durable queue separation and isolated pre-PR sandbox checks: FastAPI JWT verification, subject-scoped PostgreSQL/Alembic persistence, idempotency, audit events, GitHub App RS256 authentication, GitHub App installation verification (`POST /projects/{id}/verify-github`) and HMAC webhooks, redacted repository & failed-CI evidence collection, OpenAI Responses / Google Gemini compatibility planning and unified-diff patch generation, `JobDispatcher` (`inline` for tests, Redis Streams + `worker_main` locally, Cloud Tasks + OIDC `/internal/tasks/execute` receiver), `DockerSandboxCheckRunner` executing allowlisted `ruff`/`pytest` checks inside ephemeral air-gapped `--network=none --read-only` containers (with bounded pre-Gate-2 self-repair), constrained Gate 2 Draft PR creation/branch repair, and the React workspace client. Private GCS artifact storage, Cloud Run Jobs runner integration, SSE streaming, and organization/team RBAC remain planned for subsequent milestones.

## Target topology

```text
Browser (Firebase Hosting SPA)
  | Firebase ID token + HTTPS
  v
FastAPI API (codexforge-backend / Cloud Run API, no Docker socket)
  |- authorization, rate limits, audit, workflow state, PR delivery
  |- JobDispatcher -> Redis Streams (local) | Cloud Tasks OIDC (cloud)
  v
codexforge-worker (worker_main / internal Cloud Tasks receiver)
  |- OpenAI / Gemini boundary (structured JSON + fallback)
  |- GitHub App boundary (RS256 JWT + bounded redacted archive snapshots)
  |- CheckRunner -> StaticCheckRunner | DockerSandboxCheckRunner
                                             |
                                             v
                                 codexforge-sandbox-runner (no secrets/DB)
                                             |
                                             v
                                 codexforge-sandbox (--network=none, --read-only)
```

The browser never receives GitHub App, OpenAI, database, Redis, Cloud Tasks, Cloud Storage, or cloud service-account credentials. Firebase web configuration is browser-visible by design, but it is not a server credential and must be restricted by Firebase/Google Cloud configuration.

## Approval-first data model

The initial migration defines `repositories`, `work_items`, `work_runs`, `approvals`, `audit_events`, and `idempotency_records`. Local ownership is currently derived from the verified JWT subject (`owner_subject`); organization/membership modeling is required before a multi-user tenant launch.

The work-item state graph is:

```text
DRAFT -> SNAPSHOT_PINNED -> PLAN_AWAITING_APPROVAL -> PATCH_READY
      -> CHECKS_QUEUED -> CHECKS_RUNNING -> REVIEW_READY
      -> PR_AWAITING_APPROVAL -> COMPLETE

Any permitted non-terminal state may transition to FAILED or CANCELLED.
```

Approved Stage 1 transitions dispatch background patch generation and sandbox checks (`DockerSandboxCheckRunner` or `StaticCheckRunner`), and Gate 2 approvals revalidate immutable digests immediately before GitHub writes.

Approval is a capability check, not a work-item boolean:

1. An approval belongs to one exact `work_runs` record.
2. That run must be the current attempt for its work item/stage, must have succeeded, and must carry a valid pinned commit SHA plus immutable artifact SHA-256.
3. The stored approval snapshots the same commit/digest.
4. A guarded worker transition requires the exact run ID and compares every value under the transaction boundary.
5. Reset/retry operations supersede prior approval-capable attempts, making stale approvals fail closed.

See [ADR-0004](../adr/0004-immutable-run-bound-approvals.md) and the [workflow feature specification](../features/approval-first-workflow.md).

## Trust boundaries

| Boundary | Required control |
| --- | --- |
| Browser -> API | Firebase/OIDC issuer, audience, signature, expiry validation; explicit CORS allowlist; rate limits; safe error handling. |
| API -> GitHub | GitHub App installation verification, owner/repository/commit validation, short-lived server-side tokens, approval revalidation immediately before a write. |
| API/worker -> model | Server-mediated OpenAI Responses / Gemini boundary with strict structured JSON schemas, redacted/bounded evidence, call correlation, safety identifier, and no shell/GitHub/cloud capability. |
| Worker -> workspace | Ephemeral `--network=none --read-only` sandbox isolation, allowed checkout/ref, allowlisted `ruff`/`pytest` command profiles, resource/network limits, cancellation checks, and output redaction. |
| Service -> cloud | Least-privilege per-service account, Secret Manager, private data paths, immutable artifacts, audit logs. |

## Capacity baseline

The initial production target is 100–200 concurrent interactive users, not unlimited concurrent repository jobs. The API is stateless and has a Cloud Run maximum instance guardrail; Redis absorbs rate-limit/lock activity, Cloud SQL remains authoritative, and Cloud Tasks bounds worker delivery. Initial Terraform values cap the queue at 10 concurrent dispatches and 2 dispatches/second and cap API instances at 10. These are starting safety limits, not load-test proof.

Before production, validate Cloud SQL connection pooling, authenticated-subject and future tenant/project rate limits, queue saturation, model/provider budgets, artifact size limits, test-run duration, and degraded behavior under the expected concurrent load. The API deliberately does not apply a request-client IP bucket to authenticated traffic: Cloud Run and local Nginx can present one shared proxy address and turn it into a global throttle. Apply public IP/volumetric protection at the trusted edge (for example, Cloud Armor) before exposing unauthenticated endpoints; add an application-level forwarded-IP policy only when a concrete trusted-proxy contract is deployed and tested.
