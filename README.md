# AI Delivery Engineer

A full-stack application for AI-assisted software delivery operations.

## Structure

- `frontend/` - Next.js application
- `backend/` - FastAPI application
- `docker-compose.yml` - Local frontend and backend services
- `.github/workflows/` - CI workflows

## Run locally

Start the backend:

```powershell
cd backend
python -m pip install -r requirements.txt
python -m uvicorn app.main:app --reload --port 8000
```

Start the frontend:

```powershell
cd frontend
npm install
npm run dev
```

Open http://localhost:3000. The backend health endpoint is available at http://localhost:8000/health.

## Docker Compose

```powershell
docker compose up --build
```

## Repository intelligence persistence

Repository snapshots, indexes, and dependency graphs are cached by GitHub
repository ID (or normalized `owner/repository` identity when unavailable) and
immutable commit SHA. Without a database URL, the service uses a process-local
cache. For persistence, configure
`REPOSITORY_INTELLIGENCE_DATABASE_URL` with a PostgreSQL SQLAlchemy URL, then
run the migration from `backend/`:

```powershell
$env:REPOSITORY_INTELLIGENCE_DATABASE_URL = "postgresql+psycopg://user:password@localhost/ai_delivery_engineer"
alembic upgrade head
```

Artifacts are immutable per repository and commit. Incompatible schema versions
are invalidated and rebuilt; cache invalidation removes one repository/commit
entry and its dependent artifacts. Incremental indexing is attempted only when
the cached commit is the current commit's first parent and GitHub's comparison
matches the snapshot file changes. Otherwise the service performs a full index.

## PR quality analysis

The backend exposes `POST /api/v1/quality/run` for a separate, read-only
code-quality analysis workflow. Configure `AI_CODE_QUALITY_API_TOKEN`,
`AI_CODE_QUALITY_ENABLED`, `AI_CODE_QUALITY_MAX_FINDINGS`,
`AI_CODE_QUALITY_MAX_CONTEXT_CHARS`, `AI_CODE_QUALITY_MIN_CONFIDENCE`,
`GEMINI_API_KEY`, and the GitHub App credentials.
Send the quality token as `X-Code-Quality-Token` together with `owner`, `repo`,
`pull_number`, and `installation_id`. Unlike the PR review endpoint, quality
analysis has no publication option; it never submits a GitHub review.

Both workflows consume repository intelligence at the PR head commit. Static
checks run locally and semantic findings are validated against added diff lines.
Quality checks cover unresolved repository imports, parser diagnostics,
Python unused imports and complexity, and explicit placeholder markers. They
do not infer whether code was AI-generated.

Offline labeled fixtures and metric helpers are in `backend/evaluation/` and
`backend/app/modules/{reviews,code_quality}/evaluation.py`. Run them with
`cd backend; python -m pytest tests/test_phase3_quality.py -q`. The small
hand-authored fixtures measure deterministic rule behavior only; they are not a
representative estimate of semantic model accuracy. End-to-end PR review and
semantic quality accuracy have not yet been measured against a held-out,
labeled dataset.

## CI/CD diagnosis

The GitHub webhook endpoint also accepts `workflow_run`, `workflow_job`,
`check_run`, and `check_suite` events. Subscribe the GitHub App webhook to
those events and configure `GITHUB_WEBHOOK_SECRET`; requests are HMAC-verified
before parsing. The App needs read access to Actions, Checks, and repository
contents. CI diagnosis requires `GEMINI_API_KEY` and the existing GitHub App
credentials.

CI event deduplication uses the shared PostgreSQL database configured by
`REPOSITORY_INTELLIGENCE_DATABASE_URL`. Apply migrations from `backend/` before
enabling CI webhooks:

```powershell
alembic upgrade head
```

Set `CI_DIAGNOSIS_ENABLED=true` to process failed terminal events. Success and
non-terminal events are recorded as ignored. The handler fails closed if the
database is unavailable or migrations have not been applied. Log archives and
prompt context are bounded by `CI_MAX_LOG_ARCHIVE_BYTES`, `CI_MAX_LOG_CHARS`,
and `CI_MAX_CONTEXT_CHARS`; captured logs and model output are redacted and
validated against the exact event commit. Diagnosis is returned to the webhook
caller only; it does not post GitHub comments or modify repositories.

Run the deterministic CI fixture and workflow tests from `backend/` with
`python -m pytest tests/test_phase4_ci.py -q`. The small hand-authored
classification fixtures measure deterministic rule behavior only; semantic
diagnosis accuracy and production accuracy have not been measured on a
representative labeled dataset.

## Controlled repair proposals

Phase 5 adds a service-level workflow that consumes validated PR review and/or
CI diagnosis reports at one commit. A caller supplies the target branch; both
planning and application verify that it still points to the report commit.
Planning uses repository intelligence to constrain eligible paths, generates
complete file content through structured model output, and creates a
deterministic unified diff. It never executes generated text.

Repair operations require the shared database and migration `0003`:

```powershell
cd backend
alembic upgrade head
```

The application lifecycle is deliberately separate:

1. `create_repair_proposal(...)` returns a patch proposal and records its
   digest.
2. An authenticated human action calls `record_human_approval(...)` with
   `RepairApprovalKind.APPLY_PATCH`.
3. `apply_approved_repair(...)` requires that exact approval, rechecks the
   branch commit and every Git blob SHA, then writes only to a new isolated
   workspace.
4. `cleanup_repair_workspace(...)` removes the workspace and records the
   cleanup.

The approval call must be made from an identity-authenticated human interface;
the service stores the supplied actor identifier but this repository does not
yet provide that UI/API authentication adapter. `PUBLISH_GITHUB_PR` is a
separate approval scope, but Phase 5 has no PR publishing implementation.
No repair is triggered by a webhook, and no GitHub branch or repository
worktree is modified.

Sensitive paths (including environment files, private-key files, and
`.github/workflows/`) are excluded. Secret-like source files are rejected
before model submission. Limits are configurable with `REPAIR_MAX_FILES`,
`REPAIR_MAX_FILE_BYTES`, `REPAIR_MAX_CONTEXT_CHARS`,
`REPAIR_OPERATION_TIMEOUT_SECONDS`,
`REPAIR_APPLICATION_LEASE_SECONDS`, and `REPAIR_WORKSPACE_ROOT`.

Run deterministic repair tests from `backend/` with
`python -m pytest tests/test_phase5_repairs.py -q`. Generated patches are
proposals only; Phase 5 does not claim they are correct or working. Independent
verification remains out of scope.

## Independent repair verification

Phase 6 exposes the service-level `verify_approved_repair(...)` workflow. It
requires the exact persisted `APPLY_PATCH` approval, verifies the proposal
digest and base commit, and loads repository intelligence at that commit.
Separate baseline and patched workspaces are built from the Git tree; the
approved unified diff and each source blob SHA are checked before any project
command runs.

Apply the verification audit migration from `backend/`:

```powershell
alembic upgrade head
```

Verification uses a fixed command allowlist selected from project
configuration: configured Python pytest/build/Ruff/mypy checks and configured
Node test/build/lint/TypeScript checks. Node dependencies are installed only
with `npm ci --offline --ignore-scripts`; no package lifecycle scripts or
network access are allowed during installation. Python dependencies are not
installed dynamically; the Python image must already contain the required
locked project dependencies and check tools.

Set `VERIFICATION_PYTHON_IMAGE` and/or `VERIFICATION_NODE_IMAGE` to approved,
locally available container image references pinned by `@sha256:<digest>`.
Images are never pulled by verification. Each check runs in a fresh Docker
container with no network, a read-only container root, no Linux capabilities,
a non-root UID, process/memory/CPU/output limits, and only a disposable
repository copy mounted writable. Do not use images containing application
credentials. Project tests, builds, and lint scripts are untrusted code even
inside this boundary.
The writable bind mount has no filesystem quota; operate verification on
dedicated storage with capacity monitoring. A failed container-cleanup attempt
is recorded and prevents a `VERIFIED` result.

The report records the proposal digest, base commit, check IDs, command
identifiers, image digests, lock/config digests, tool versions, exit status,
output hashes, and bounded redacted excerpts. It distinguishes regressions
from identical baseline failures and reports when an original CI failure was
not reproduced, remains unresolved, or could not be checked. When a CI report
is supplied, callers must map its original failure to local check IDs using
`original_failure_check_ids`; without that explicit mapping, resolution is
reported as unavailable and the result cannot be `VERIFIED`. `VERIFIED` is
reserved for cases where every planned check ran and passed, with any mapped
CI failure reproduced and resolved. A repeated request with the same
verification UUID returns its persisted report; use a new UUID for a new run.

Limits are configurable with `VERIFICATION_CHECK_TIMEOUT_SECONDS`,
`VERIFICATION_OPERATION_TIMEOUT_SECONDS`, `VERIFICATION_MAX_FILES`,
`VERIFICATION_MAX_FILE_BYTES`, `VERIFICATION_MAX_REPOSITORY_BYTES`,
`VERIFICATION_MAX_OUTPUT_BYTES`, and `VERIFICATION_WORKSPACE_ROOT`.
Sensitive paths and secret-bearing files are excluded from the workspace and
listed in the report. Verification is service-level only; it does not publish,
merge, or modify the original repository. Run deterministic tests from
`backend/` with `python -m pytest tests/test_phase6_verification.py -q`.

## Phase 7 delivery orchestration

The delivery orchestrator is an independent LangGraph that delegates to the
existing PR review, code-quality, CI diagnosis, repair, and verification
services. Specialist workflows remain separate and their reports must match
the delivery's repository and immutable source commit. The orchestrator does
not duplicate specialist logic, publish reviews, create fix PRs, or merge.

```text
Authenticated job API
        |
        v
PostgreSQL job row + lifecycle audit + notification outbox
        |
        v
PostgreSQL lease-claimed worker -- PostgreSQL LangGraph checkpoint
        |
        +--> PR review --> code quality --> CI diagnosis
        |                              |
        |                              v
        +--> repair planning --[APPLY_PATCH approval]--> patch application
                                                       |
                                                       v
                                           independent verification
        |
        v
Commit-validated consolidated report
```

Jobs move through `pending -> running -> completed | partial | failed |
timed_out | awaiting_approval | cancelled`. Running jobs may also enter
`cancel_requested`; a worker observes that request and records a cancelled
terminal report. A worker that disappears leaves a lease; another worker may
recover the job after the lease expires, resuming from the PostgreSQL
LangGraph checkpoint. A cancelled job whose worker disappears is finalized as
cancelled after its lease expires rather than remaining stuck. Retry attempts are bounded by
`AI_DELIVERY_MAX_ATTEMPTS`. Specialist failures and unavailable results remain
visible and are never treated as success. The report and lifecycle events
retain specialist-level status, failure category, and redacted message.

Configure PostgreSQL and apply migrations from `backend/` before running the
API or workers:

```powershell
$env:REPOSITORY_INTELLIGENCE_DATABASE_URL = "postgresql+psycopg://user:password@localhost/ai_delivery_engineer"
$env:AI_DELIVERY_API_TOKEN = "<secret>"
alembic upgrade head
```

`0005_delivery_orchestration` creates the job, event, outbox, and global worker
slot tables. LangGraph's `AsyncPostgresSaver` creates its checkpoint tables
through its own `setup()` call at worker startup; the PostgreSQL role needs
permission to create those tables. Set `AI_DELIVERY_WORKER_ENABLED=true` to
run the polling worker in the API process, or disable it and run a separately
managed worker from `backend/` with
`python -m app.modules.delivery.worker`. The default enables the worker only
when `REPOSITORY_INTELLIGENCE_DATABASE_URL` is configured.

The API is mounted under `/api/v1/delivery`:

- `POST /jobs` creates a job; requires `X-Delivery-Token` and
  `Idempotency-Key`. Repeated identical submissions return the existing job;
  mismatched reuse is a conflict. CI delivery IDs are independently
  deduplicated.
- `GET /jobs/{job_id}` reads the persisted status and report.
- `GET /jobs/{job_id}/events` reads lifecycle audit events.
- `POST /jobs/{job_id}/cancel` requests cancellation.

The request contains `owner`, `repo`, `installation_id`, and a full
`source_commit_sha`, plus selected workflow inputs such as `pull_number`,
`run_review`, `run_code_quality`, or `ci_event`. Repair planning requires a
target ref and stops at the `APPLY_PATCH` approval gate. Patch application
requires the separately persisted, approved proposal and approval ID; the
verification request is separately validated. GitHub publication and
fix-PR creation are not implemented by this phase and remain separate
approval scopes.

Concurrency uses PostgreSQL worker-slot leases (1-32 slots), not Redis or a
second queue. Configure `AI_DELIVERY_MAX_CONCURRENCY`,
`AI_DELIVERY_MAX_ATTEMPTS`, `AI_DELIVERY_SPECIALIST_TIMEOUT_SECONDS`,
`AI_DELIVERY_JOB_TIMEOUT_SECONDS`, `AI_DELIVERY_JOB_LEASE_SECONDS`, and
`AI_DELIVERY_POLL_INTERVAL_SECONDS`. Keep concurrency configuration and
notification-provider configuration consistent across worker replicas. The
lease must exceed the job timeout. A provider-neutral notification outbox is
included; without a configured provider, pending notifications are explicitly
marked `skipped`, not reported as delivered. Provider failures are retried
with bounded backoff and an idempotency key.

The orchestration LangSmith span contains delivery ID, repository, commit,
requested workflow names, outcome statuses, and approval transition only.
Request bodies, source code, findings, and reports are excluded. When LangSmith
is not configured, the worker and API use structured local logging.

Run offline delivery orchestration tests from `backend/` with
`python -B -m pytest tests/test_phase7_delivery.py -q`. These tests use
SQLite, mocked specialists, and `MemorySaver` for graph recovery. PostgreSQL
job claiming and durable checkpoint recovery have not been verified against a
live PostgreSQL server. Actual Docker execution for Phase 6 remains
unverified; verification is therefore not a claim that proposed patches work.
