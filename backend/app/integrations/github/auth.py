
import os
import time
from pathlib import Path
from typing import Any

import httpx
import jwt
from dotenv import load_dotenv


# backend/ directory
BACKEND_DIR = Path(__file__).resolve().parents[3]

# Load backend/.env explicitly
load_dotenv(BACKEND_DIR / ".env")


GITHUB_API_URL = "https://api.github.com"
GITHUB_API_VERSION = "2022-11-28"


def _get_required_env(name: str) -> str:
    value = os.getenv(name)

    if not value:
        raise RuntimeError(
            f"Missing required environment variable: {name}"
        )

    return value


def _get_private_key() -> str:
    key_path = Path(
        _get_required_env("GITHUB_PRIVATE_KEY_PATH")
    )

    if not key_path.is_absolute():
        key_path = BACKEND_DIR / key_path

    if not key_path.is_file():
        raise FileNotFoundError(
            f"GitHub private key not found at: {key_path}"
        )

    return key_path.read_text(encoding="utf-8")


def generate_app_jwt() -> str:
    """
    Generate a short-lived JWT that authenticates
    this application as a GitHub App.
    """

    app_id = _get_required_env("GITHUB_APP_ID")
    private_key = _get_private_key()

    now = int(time.time())

    payload = {
        "iat": now - 60,
        "exp": now + (9 * 60),
        "iss": app_id,
    }

    return jwt.encode(
        payload,
        private_key,
        algorithm="RS256",
    )


async def get_installation_access_token(
    installation_id: int | None = None,
) -> dict[str, Any]:
    """
    Exchange a GitHub App JWT for an installation access token.

    The returned token is scoped to the repositories and
    permissions granted to this app installation.
    """

    if installation_id is None:
        installation_id = int(
            _get_required_env("GITHUB_INSTALLATION_ID")
        )

    app_jwt = generate_app_jwt()

    url = (
        f"{GITHUB_API_URL}/app/installations/"
        f"{installation_id}/access_tokens"
    )

    headers = {
        "Authorization": f"Bearer {app_jwt}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": GITHUB_API_VERSION,
    }

    async with httpx.AsyncClient(timeout=20.0) as client:
        response = await client.post(
            url,
            headers=headers,
        )

    if response.status_code != 201:
        raise RuntimeError(
            "Failed to create GitHub installation token: "
            f"HTTP {response.status_code} - {response.text}"
        )

    return response.json()
