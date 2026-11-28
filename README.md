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
