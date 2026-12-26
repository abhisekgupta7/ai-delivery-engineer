# Deploy for free

| Part | Where |
|---|---|
| Website and console | Vercel |
| API, worker and PostgreSQL | Railway, Free plan |

Railway's Free plan includes $5 of usage a month and needs no card. Idle, the
container and database used about 180 MB of memory together, which is roughly
$2 a month at Railway's prices. If the credit runs out, services stop until the
next month, so check the usage page. Do not move the backend to a host that
sleeps: the worker has to keep running, and GitHub does not resend webhooks
that were missed.

## 1. Website on Vercel

Import the repository and keep the repository root as Root Directory.
`vercel.json` selects the `frontend` folder. No variables are needed for the
website and the evaluation pages.

## 2. Owner sign-in

One person approves fixes, so no login provider is needed. From `backend/`:

```powershell
python scripts\owner_token.py | Set-Clipboard
```

The first run creates a private key in `backend/secrets/`, which Git ignores, and
the matching public key in `frontend/public/jwks.json`. Commit the public key and
deploy the website, because the backend reads it from there. Each run copies a new
token that is valid for 24 hours. Treat it like a password.

For a team, use any OIDC provider instead by changing the five login variables
below.

## 3. Backend on Railway

1. Create a project and add a PostgreSQL database named `Postgres`.
2. Add a service from this repository. Set Root Directory to `/backend`.
3. Set the pre-deploy command to `alembic upgrade head`, the health check path
   to `/ready`, and leave Serverless off.
4. Add these variables:

```ini
PORT=8000
REPOSITORY_INTELLIGENCE_DATABASE_URL=postgresql+psycopg://${{Postgres.PGUSER}}:${{Postgres.PGPASSWORD}}@${{Postgres.PGHOST}}:${{Postgres.PGPORT}}/${{Postgres.PGDATABASE}}
GITHUB_APP_ID=
GITHUB_WEBHOOK_SECRET=
GITHUB_PRIVATE_KEY=            # the whole .pem file, with its line breaks
GEMINI_API_KEY=
GEMINI_MODEL=gemini-3.5-flash-lite
OIDC_ISSUER=ai-delivery-engineer-owner
OIDC_AUDIENCE=ai-delivery-engineer
OIDC_JWKS_URL=https://<vercel-domain>/jwks.json
PLATFORM_BOOTSTRAP_ISSUER=ai-delivery-engineer-owner
PLATFORM_BOOTSTRAP_SUBJECT=owner
METRICS_TOKEN=                 # any long random text
```

Leave the comments out. Generate a public domain, then open
`https://<railway-domain>/ready`. It names any setting that is missing.

## 4. Connect everything

1. In the GitHub App, set the webhook URL to
   `https://<railway-domain>/api/v1/webhooks/github`.
2. In Vercel, set `BACKEND_URL` to `https://<railway-domain>` and redeploy.
3. Register your repository. Run this from `backend/`, with your own values:

```powershell
$api = "https://<railway-domain>/api/v1/platform/organizations"
$installation = 12345678   # the number at the end of the installation's URL
$headers = @{ Authorization = "Bearer $(python scripts\owner_token.py)" }
function Send($url, $body) {
    Invoke-RestMethod $url -Method Post -Headers $headers `
        -ContentType "application/json" -Body ($body | ConvertTo-Json)
}
$org = Send $api @{ slug = "my-team" }
$headers["X-Organization-ID"] = $org.organization_id
$base = "$api/$($org.organization_id)"
Send "$base/github-installations" @{ installation_id = $installation }
Send "$base/repositories" @{
    owner = "<owner>"; repository = "<repo>"; installation_id = $installation
}
```

4. Copy a token as in step 2, sign in to the console with it, and open a pull
   request.
