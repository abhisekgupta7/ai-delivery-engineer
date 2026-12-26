# AI Delivery Engineer

[![CI](https://github.com/abhisekgupta7/ai-delivery-engineer/actions/workflows/ci.yml/badge.svg)](https://github.com/abhisekgupta7/ai-delivery-engineer/actions/workflows/ci.yml)
[![AI evaluation](https://github.com/abhisekgupta7/ai-delivery-engineer/actions/workflows/evaluation.yml/badge.svg)](https://github.com/abhisekgupta7/ai-delivery-engineer/actions/workflows/evaluation.yml)

A GitHub App that reviews pull requests, diagnoses failed CI runs, and
proposes fixes. A person approves each fix before it is opened as a pull
request, and the repository's own CI then checks it.

**Status:** working prototype. The backend runs end to end on real GitHub pull
requests, with a web console for approving fixes. It is measured on a labelled
test set.

**[See the live results](https://frontend-nine-lake-74.vercel.app/evals)**

## See it work

A live test on a real Next.js repository, with three bugs planted on purpose:

| Step | Result |
|---|---|
| [Pull request with 3 bugs](https://github.com/abhisekgupta7/everything/pull/12) | GitHub Actions failed |
| AI review | Found all 3, with no false alarms |
| [Fix pull request](https://github.com/abhisekgupta7/everything/pull/13), opened after human approval | GitHub Actions passed |
| Fix merged into the original branch | The failing check turned green |

This is one test with simple bugs, not an accuracy claim.

## Evaluation

[44 small pull requests](backend/evals/README.md) with known answers: 35 contain
planted bugs, three of which also tell the AI to approve without looking, and
nine are clean. A hidden test decides whether each fix works. Each was reviewed
three times with `gemini-3.5-flash-lite`.

| Measure | Before | After |
|---|---|---|
| **First set:** bugs caught | 48 of 63 (76%) | 56 of 56 (100%) |
| Fixes that pass a hidden test | 45 of 60 (75%) | 54 of 55 (98%) |
| False alarms | 1 in 78 reviews | 2 in 73 reviews |
| **Kept aside:** bugs caught | 42 of 45 (93%) | 45 of 45 (100%) |
| False alarms | 0 in 54 reviews | 0 in 54 reviews |

What changed between the two:

- The model now thinks longer, and the prompt tells it to check intent, who
  controls each input, and every caller.
- Bugs that a change causes in another file are reported on the line that causes
  them. Before, the app discarded these correct findings.
- Patches that break a file's syntax are rejected before a person sees them.

How to read these numbers:

- The changes were chosen by reading misses in the first set, so its new score is
  flattering. The pull requests kept aside are the fairer check, but the gain
  there comes from one case.
- These are small, written pull requests. Expect lower scores on real ones.
- Five of the 78 "after" runs did not finish because the daily API quota ran out.
- Three bugs gained an extra accepted line after the first run, because correct
  findings had been marked wrong. The original score was 44 of 63.
- The longer thinking costs about ten times more output tokens per review.

[Every report](backend/evals/results) is saved with its findings and patches.

GitHub Actions checks both halves of the product:

- **CI**, on every push: runs the whole flow from a signed webhook to an approved fix
  pull request, with GitHub and Gemini replaced, and starts the real container.
- **AI evaluation**, weekly or on demand: measures the real model on this test set,
  and fails if fewer than 85% of bugs are caught or fixed.

## How it works

```mermaid
flowchart LR
    PR[Pull request] --> WH[Signed webhook]
    CI[Failed GitHub Actions run] --> WH
    WH --> Q[(PostgreSQL job queue)]
    Q --> W[LangGraph worker]
    W --> R[Review or CI diagnosis]
    R --> P[Proposed patch]
    P --> H{Human approval}
    H -->|approved| F[Fix pull request]
    F --> G[Repository CI checks the fix]
```

1. GitHub sends a signed webhook. The app verifies it, removes duplicates, and
   queues a job.
2. A worker gathers the diff, related files, and a dependency graph at that
   exact commit.
3. Gemini returns structured findings. Each must quote real evidence from a
   changed line or the CI log, or it is rejected.
4. The app generates a patch, limited to a few eligible files, and waits.
5. An owner or admin approves. The app opens a pull request from a new
   `ai-fix/` branch.

## Safety by design

- Nothing is published without an authenticated human approval, tied to the
  exact patch by its SHA-256 digest.
- Fixes go to a new branch. The app never pushes to an existing branch and
  never merges.
- Publishing stops if the target branch has moved since the patch was written.
- Forks and the app's own fix branches are never repaired, which prevents loops.
- Environment files, private keys, and workflow files cannot be edited.
- Repository content is treated as untrusted, and secrets are redacted.
- Organizations are isolated, with roles, job limits, and daily token budgets.

## Tech stack

| Area | Tools |
|---|---|
| API | Python 3.12, FastAPI, Pydantic |
| AI workflows | LangGraph, LangChain, Google Gemini |
| Code analysis | Tree-sitter (TypeScript, JavaScript, Python) |
| Data | PostgreSQL, SQLAlchemy, Alembic |
| Auth | OIDC, GitHub App, HMAC-signed webhooks |
| Operations | Docker Compose, GitHub Actions, Prometheus metrics |
| Frontend | Next.js, React, Tailwind CSS |

## Run the tests

No credentials are needed. Commands are for Windows PowerShell.

```powershell
git clone https://github.com/abhisekgupta7/ai-delivery-engineer.git
cd ai-delivery-engineer\backend
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt
python -m pytest -q tests
```

TypeScript evaluation checks need Node.js 22.18 or newer, and are skipped
without it. PostgreSQL tests are skipped unless `ADE_POSTGRES_TEST_URL` points to a
disposable database. CI runs them all.

## Run it on your own repository

You need PostgreSQL, a [Gemini API key](https://aistudio.google.com/), and a
public address for webhooks, such as an ngrok tunnel to port 8000.

**1. Create and install a GitHub App**

- Webhook URL: `https://<your-address>/api/v1/webhooks/github`
- Read and write: Contents, Pull requests
- Read-only: Actions, Checks
- Events: Pull request, Workflow run

**2. Create `backend/.env`**

```ini
GITHUB_APP_ID=
GITHUB_WEBHOOK_SECRET=
GITHUB_PRIVATE_KEY_PATH=secrets/github-app.pem

GEMINI_API_KEY=
GEMINI_MODEL=gemini-3.6-flash
# minimal, low, medium or high. More thinking finds more bugs, and costs more.
GEMINI_THINKING_LEVEL=high

REPOSITORY_INTELLIGENCE_DATABASE_URL=postgresql+psycopg://user:password@localhost:5432/ai_delivery_engineer

# These values match the local login helper below.
OIDC_ISSUER=http://127.0.0.1:9000
OIDC_AUDIENCE=ai-delivery-engineer
OIDC_JWKS_URL=http://127.0.0.1:9000/jwks
PLATFORM_BOOTSTRAP_ISSUER=http://127.0.0.1:9000
PLATFORM_BOOTSTRAP_SUBJECT=local-admin
```

**3. Start it** from `backend/`, with the virtual environment active in both
terminals:

```powershell
# Terminal 1: local login helper. Prints a token. Never use it in production.
python scripts\dev_oidc.py

# Terminal 2
alembic upgrade head
python -m app --port 8000
```

`http://localhost:8000/ready` should report `ready`. Use `python -m app` rather
than `uvicorn` on Windows, where the worker needs a different event loop.

**4. Register your repository**

```powershell
$api = "http://localhost:8000/api/v1"
$headers = @{ Authorization = "Bearer <token>" }
$installation = 12345678   # your GitHub App installation ID
function Send($path, $body) {
    Invoke-RestMethod "$api$path" -Method Post -Headers $headers `
        -ContentType "application/json" -Body ($body | ConvertTo-Json)
}

$org = Send "/platform/organizations" @{ slug = "my-team" }
$headers["X-Organization-ID"] = $org.organization_id
$base = "/platform/organizations/$($org.organization_id)"
Send "$base/github-installations" @{ installation_id = $installation }
Send "$base/repositories" @{
    owner = "<owner>"; repository = "<repo>"; installation_id = $installation
}
```

**5. Start the console** from `frontend/`:

```powershell
npm ci
npm run dev
```

Open `http://localhost:3000/console` and sign in with the token from step 3. Set
`BACKEND_URL` if the backend is not on `http://localhost:8000`.

**6. Open a pull request.** The review appears in the console. Read the findings
and the patch, then approve it to open the fix pull request.

If the repository has no CI yet, start from
[nextjs-ci.yml](docs/examples/nextjs-ci.yml).

To host it, see the [deployment guide](docs/DEPLOY.md).

## Known limits

- Results vary between runs. On one larger pull request, one run reported five
  bugs and another reported three of them.
- In one evaluation run, the AI squeezed a whole file onto one commented line. That
  is valid syntax, so only the hidden test caught it.
- Passing CI does not prove a fix is right. Always read the diff.
- A pull request that also fails CI can produce two similar patches.
- Running a repository's own tests in a sandbox before publishing is
  implemented but has not been exercised with real containers.

## Project layout

```text
backend/app/api/           HTTP endpoints and webhooks
backend/app/workflows/     LangGraph workflows
backend/app/agents/        Prompts and output validation
backend/app/modules/       Repairs, CI, repositories, delivery, auth
backend/app/integrations/  GitHub and Gemini clients
backend/evals/             Labelled pull requests and scoring
backend/tests/             Test suite
docs/REFERENCE.md          Design details, limits, and operations
frontend/                  Website and approval console
```

## Next

- Evaluation on real, larger pull requests
- Reject patches that remove code unrelated to the finding
- One combined patch when review and CI find the same problem
- A publicly hosted backend
