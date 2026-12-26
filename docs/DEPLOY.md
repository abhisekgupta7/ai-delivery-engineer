# Deploy for free

| Part | Where |
|---|---|
| Website and console | Vercel |
| API, worker and PostgreSQL | Railway, Free plan |
| Login | Auth0, or any other OIDC provider |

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

## 2. Login on Auth0

1. Create an API. Use `ai-delivery-engineer` as its identifier, and RS256.
2. Create a Machine to Machine application, and authorize it for that API.
3. Keep its domain, client ID and client secret at hand.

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
OIDC_ISSUER=https://<auth0-domain>/     # the last slash matters
OIDC_AUDIENCE=ai-delivery-engineer
OIDC_JWKS_URL=https://<auth0-domain>/.well-known/jwks.json
PLATFORM_BOOTSTRAP_ISSUER=https://<auth0-domain>/
PLATFORM_BOOTSTRAP_SUBJECT=<client-id>@clients
METRICS_TOKEN=                 # any long random text
```

Leave the comments out. Generate a public domain, then open
`https://<railway-domain>/ready`. It names any setting that is missing.

## 4. Connect everything

1. In the GitHub App, set the webhook URL to
   `https://<railway-domain>/api/v1/webhooks/github`.
2. In Vercel, set `BACKEND_URL` to `https://<railway-domain>` and redeploy.
3. Get a token. It is valid for 24 hours:

```powershell
$login = @{
    grant_type = "client_credentials"; audience = "ai-delivery-engineer"
    client_id = "<client-id>"; client_secret = "<client-secret>"
}
(Invoke-RestMethod "https://<auth0-domain>/oauth/token" -Method Post -Body $login).access_token
```

4. Register your repository as in step 4 of the README, with this token and
   `$api = "https://<railway-domain>/api/v1"`.
5. Sign in to the console with the token, and open a pull request.
