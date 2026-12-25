# Technical reference

Design details, limits, and operations for each part of the system. Start with
the [README](../README.md) for an overview and setup.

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
code-quality analysis workflow. Configure
`AI_CODE_QUALITY_ENABLED`, `AI_CODE_QUALITY_MAX_FINDINGS`,
`AI_CODE_QUALITY_MAX_CONTEXT_CHARS`, `AI_CODE_QUALITY_MIN_CONFIDENCE`,
`GEMINI_API_KEY`, and the GitHub App credentials.
Authenticate with an OIDC bearer token and `X-Organization-ID`; the requested
repository and installation must be registered to that organization. Unlike
the PR review endpoint, quality analysis has no publication option; it never
submits a GitHub review.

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

## Pull request webhooks

Signed `pull_request` events (`opened`, `reopened`, `synchronize`) for a
registered repository queue one PR review job per GitHub delivery. The webhook
response contains the `job_id`; read the report from
`GET /api/v1/delivery/jobs/{job_id}`. Queued reviews are not posted to GitHub.

### Automatic fixes

With `AUTO_REPAIR_ENABLED=true` (the default), PR findings and failed
`workflow_run` events also produce a proposed patch. The job then waits in
`awaiting_approval`. After reading the diff in the job report, an owner or
admin calls `POST /api/v1/delivery/jobs/{job_id}/publish-fix`. That records
the approval and opens a pull request from a new `ai-fix/` branch into the
reviewed branch, where the repository's own CI checks it.

Nothing is pushed to an existing branch or merged. Forks and `ai-fix/`
branches are never repaired, and publishing stops if the reviewed branch has
moved. Publishing needs the GitHub App to have write access to Contents and
Pull requests. `docs/examples/nextjs-ci.yml` is a starter CI workflow.

## CI/CD diagnosis

The GitHub webhook endpoint accepts `workflow_run`, `workflow_job`,
`check_run`, and `check_suite` events. Subscribe the GitHub App webhook to
those events and configure `GITHUB_WEBHOOK_SECRET`; requests are HMAC-verified
before parsing. The App needs read access to Actions, Checks, and repository
contents. The handler deduplicates and persists eligible events as delivery
jobs, then acknowledges them; it does not run AI diagnosis inline. The
background delivery worker performs diagnosis at the webhook commit SHA.
CI diagnosis requires `GEMINI_API_KEY` and the existing GitHub App credentials.

CI event deduplication uses the shared PostgreSQL database configured by
`REPOSITORY_INTELLIGENCE_DATABASE_URL`. Apply migrations from `backend/` before
enabling CI webhooks:

```powershell
alembic upgrade head
```

Set `CI_DIAGNOSIS_ENABLED=true` to queue failed terminal events. Success and
non-terminal events are recorded as ignored. The handler fails closed if the
database is unavailable or migrations have not been applied. Log archives and
prompt context are bounded by `CI_MAX_LOG_ARCHIVE_BYTES`, `CI_MAX_LOG_CHARS`,
and `CI_MAX_CONTEXT_CHARS`; captured logs and model output are redacted and
validated against the exact event commit. Diagnosis does not post GitHub
comments or modify repositories.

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

Repair operations require the shared database and current migrations:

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

The Phase 8 approvals API derives the approving issuer and subject from the
validated OIDC bearer token and enforces the organization approver role.
`PUBLISH_GITHUB_PR` is a separate approval scope, used by the `publish-fix`
endpoint described under Automatic fixes. Existing GitHub branches are never
modified.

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

The API is mounted under `/api/v1/delivery`. Requests require an OIDC bearer
token and `X-Organization-ID`; repository and installation ownership are
checked against the organization's registry:

- `POST /jobs` creates a job; requires `Idempotency-Key`. Repeated identical
  submissions return the existing job;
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
verification request is separately validated. Opening a fix pull request is a
separate approval scope; see Automatic fixes above.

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

## Production hardening and operations

The API validates OIDC JWT signatures using `OIDC_ISSUER`, `OIDC_AUDIENCE`,
and `OIDC_JWKS_URL`. Create the first organization only with the configured
`PLATFORM_BOOTSTRAP_ISSUER` and `PLATFORM_BOOTSTRAP_SUBJECT`; that identity is
the initial owner. Owners/admins manage organization members and registered
GitHub installations/repositories through `/api/v1/platform`. Organization
roles are `owner`, `admin`, `approver`, `operator`, and `viewer`. The
`X-Organization-ID` header selects a tenant; it does not grant access without
an OIDC-authenticated membership. Do not send approver or installation
identity fields as a substitute for authorization.

Organization owners set `max_concurrent_jobs`, `daily_job_limit`, and
`daily_model_token_limit` when creating an organization (defaults: 2 active
jobs, 100 jobs/day, and 1,000,000 estimated model tokens/day). Before each
provider call, the platform reserves a conservative estimate based on prompt
length and configured maximum output tokens. Failed calls are not refunded,
so this is an operational usage guard rather than provider-billing
reconciliation; `/metrics` token and cost data is separately estimated from
provider callback usage when available.

Use the PostgreSQL SQLAlchemy URL in
`REPOSITORY_INTELLIGENCE_DATABASE_URL` and apply migrations before serving
traffic:

```powershell
cd backend
$env:REPOSITORY_INTELLIGENCE_DATABASE_URL = "postgresql+psycopg://ade:password@localhost/ai_delivery_engineer"
alembic upgrade head
```

Back up with `pg_dump --format=custom`; restore into a new, empty database
first, validate it, and only then switch application traffic:

```powershell
pg_dump -h db.example -U ade -d ai_delivery_engineer --format=custom --file=ade.dump
createdb -h db.example -U ade ai_delivery_engineer_restore
pg_restore -h db.example -U ade -d ai_delivery_engineer_restore --exit-on-error ade.dump
psql -h db.example -U ade -d ai_delivery_engineer_restore -c "SELECT version_num FROM alembic_version"
```

Keep the backup, database credentials, and OIDC/GitHub/Gemini secrets outside
the repository. Schedule and monitor backups, encrypt them at rest, and
regularly test restore to a separate database. For rollback, stop workers,
restore the previous application image, and apply only a reviewed database
migration rollback or restore; do not assume an application rollback also
reverses schema changes. The backup/restore commands were exercised against
the isolated PostgreSQL test cluster; production backup retention, encryption,
and deployment rollback have not been tested.

Compose binds API ports to loopback, uses secret files, a read-only backend
root filesystem, non-root execution, dropped capabilities, and CPU/memory/PID
limits. The backend intentionally has no Docker socket. Verification requires
a separately operated, restricted Docker execution service/host and is not
ready in the Compose deployment as written. Do not enable verification until
that boundary, actual container execution, disk quotas, and cleanup have been
tested. Image references in the backend Dockerfile and Compose file are
digest-pinned. The Compose stack has been built and started locally with
placeholder credentials.

`/health` is a liveness endpoint; `/ready` checks configured dependencies and,
only when a `VERIFICATION_*_IMAGE` is set, the verification runtime; `/metrics` exposes process-local Prometheus metrics.
Set `METRICS_TOKEN` to require it as a bearer token on `/metrics`. The GitHub App
key is read from `GITHUB_PRIVATE_KEY`, or else from the file at
`GITHUB_PRIVATE_KEY_PATH`.
Metrics are not a durable monitoring backend and must be scraped and protected
by deployment infrastructure. Configure rate limits, secure TLS termination,
network policy, secret rotation, PostgreSQL backups, and monitoring before
production exposure. Cost metrics are estimates when pricing variables are
configured, not provider billing records.

Validation evidence is separated deliberately: the offline/unit and SQLite
tests run with `python -m pytest -q tests` from `backend/`. Set
`ADE_POSTGRES_TEST_URL` to a disposable PostgreSQL database to run real
migration, concurrency, rollback, idempotency, and checkpoint-recreation
tests with `python -m pytest -q tests/test_phase8_postgres.py`. Actual Docker
execution, production deployment, and backup/restore remain unverified unless
separately exercised; passing unit or PostgreSQL tests does not establish those
claims. The GitHub integration has been exercised live on one repository.
