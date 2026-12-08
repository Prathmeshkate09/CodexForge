# API overview

## Status

The routes in the first table are implemented by the FastAPI service and described by its OpenAPI document. They cover GitHub App installation lookup & webhook verification, repository evidence & failed CI log collection, OpenAI Responses / Gemini compatibility planning and patch generation, isolated sandbox (`DockerSandboxCheckRunner`) and fallback static checking (`StaticCheckRunner`), Redis Streams / Cloud Tasks OIDC task dispatch (`/internal/tasks/execute`), Gate 2 constrained branch + Draft PR creation, and PR CI inspection/repair. Cloud Run Jobs sandbox invocation, private GCS build artifact storage, and SSE streaming remain deferred to subsequent milestones.

## Conventions

- Base path: `/api/v1`.
- JSON request and response fields use `snake_case`.
- Every protected route requires `Authorization: Bearer <JWT>` and resolves ownership from the verified subject; the client never supplies a trusted tenant identifier.
- `POST /projects` and `POST /work-items` require a 16–128 character `Idempotency-Key` header. If an optional body `idempotency_key` is sent, it must match the header.
- Responses expose `X-Request-ID` and `X-Correlation-ID`; safe errors omit stack traces, tokens, secrets, source archives, and raw provider failures.
- In development only, `/auth/dev/token` is hidden from OpenAPI and requires both `CODEXFORGE_ALLOW_DEV_IDENTITY=true` and an `X-Dev-Identity-Key`. It is rejected outside development/test configuration.

## Implemented routes

| Route | Method | Auth | Behavior |
| --- | --- | --- | --- |
| `/health` | `GET` | No | Service liveness response. |
| `/api/v1/health` | `GET` | No | Versioned API health response. |
| `/api/v1/auth/dev/token` | `POST` | Local-only secret header | Issues a 15-minute development JWT when explicitly enabled. |
| `/api/v1/projects` | `GET` | Bearer | Lists only projects owned by the caller subject. |
| `/api/v1/projects` | `POST` | Bearer + idempotency | Registers a repository as `pending`; it does not establish GitHub access. |
| `/api/v1/projects/{project_id}/verify-github` | `POST` | Bearer | Verifies GitHub App installation via GitHub API and activates the project. |
| `/api/v1/projects/{project_id}/verify-dev` | `POST` | Dev identity + Bearer | Development-only shortcut to mark a pending project active locally. |
| `/api/v1/webhooks/github` | `POST` | GitHub HMAC SHA-256 | Verifies GitHub App installation/installation_repositories webhook events with delivery deduplication. |
| `/api/v1/work-items` | `GET` | Bearer | Lists caller-owned work items including current `status` and `current_run_id`. `project_id` is optional. |
| `/api/v1/work-items` | `POST` | Bearer + idempotency | Creates a work item on an `active` project, queues the initial plan run, and auto-dispatches background planning. |
| `/api/v1/runs/{run_id}` | `GET` | Bearer | Returns one caller-owned run, `model_name`, plan, unified `file_patches`, `check_evidence`, approval gates, PR link, and audit timeline. |
| `/api/v1/runs/{run_id}/generate-plan` | `POST` | Bearer | Synchronously triggers or retries evidence collection and plan generation for a queued run. |
| `/api/v1/runs/{run_id}/retry-plan` | `POST` | Bearer | Supersedes a rejected, failed, or stalled draft run and queues/dispatches a fresh planning run. |
| `/api/v1/runs/{run_id}/generate-patch` | `POST` | Bearer | Runs LLM patch generation and configured `CheckRunner` (`DockerSandboxCheckRunner` or `StaticCheckRunner`) after Gate 1 approval. |
| `/api/v1/runs/{run_id}/plan-approval` | `POST` | Bearer | Records Gate 1 approval/rejection against pinned commit + plan digest and auto-dispatches background patch generation on approval. |
| `/api/v1/runs/{run_id}/pull-request-approval` | `POST` | Bearer | Records Gate 2 approval against immutable evidence and triggers constrained branch + Draft PR creation (or pushes a repair commit to an existing PR branch) on GitHub. |
| `/api/v1/runs/{run_id}/sync-pr` | `POST` | Bearer | Retries/syncs Draft PR creation or follow-up PR commit push after Gate 2 approval. |
| `/api/v1/runs/{run_id}/pr-status` | `GET` | Bearer | Inspects live PR state and latest GitHub Actions workflow check status/failing job summary for a run's Draft PR. |
| `/api/v1/runs/{run_id}/repair-pr` | `POST` | Bearer | Creates a follow-up repair work item pinned to an open same-repo PR head and queues background planning with failing CI logs. |
| `/internal/tasks/execute` | `POST` | Cloud Tasks OIDC | Mounted only when `CODEXFORGE_ENABLE_WORKER_RECEIVER=true`; executes idempotent plan/patch tasks for authenticated Cloud Tasks invoker tokens. |

## Approval contract

An approval is not a generic work-item flag. It is stored against one exact current `work_run` with its pinned repository commit SHA and immutable artifact SHA-256. Worker-only service methods revalidate all of the following immediately before the protected transition:

- matching run ID, work item, expected stage, and `is_current` flag;
- successful run status and approved decision;
- matching pinned commit SHA and artifact digest.

Resetting a work item or queuing a retry supersedes approval-capable runs. A stale browser request, delayed worker, or prior approval therefore cannot authorize a later plan, patch, branch, or draft PR.

## Error contract

| HTTP status | Meaning |
| --- | --- |
| `400` | Invalid syntax or request semantics. |
| `401` | Missing, malformed, expired, or invalid bearer credential. |
| `403` | Authenticated but not permitted for the action. |
| `404` | The resource is not visible to this caller. |
| `409` | State, approval, or idempotency conflict; refresh before retrying. |
| `422` | Well-formed input rejected by a business rule. |
| `429` | Authenticated-subject rate limit exceeded; retry using `Retry-After`. |
| `500` | Sanitized unexpected server failure; correlation/request IDs are safe to share with support. |

## Planned, not exposed

The following contracts remain future work for Milestone 3+: Cloud Run Jobs sandbox invocation, private GCS build artifact storage, and real-time SSE run progress streaming.
