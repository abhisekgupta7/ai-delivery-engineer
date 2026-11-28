
import asyncio

import httpx

from app.integrations.github.auth import (
    get_installation_access_token,
)


GITHUB_API_URL = "https://api.github.com"
TARGET_REPOSITORY = "abhisekgupta7/everything"


async def main():
    print("1. Generating GitHub installation access token...")

    token_data = await get_installation_access_token()

    access_token = token_data["token"]
    expires_at = token_data["expires_at"]

    print("   Installation token generated successfully.")
    print(f"   Expires at: {expires_at}")

    print("\n2. Checking accessible repositories...")

    headers = {
        "Authorization": f"Bearer {access_token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }

    async with httpx.AsyncClient(timeout=20.0) as client:
        response = await client.get(
            f"{GITHUB_API_URL}/installation/repositories",
            headers=headers,
            params={"per_page": 100},
        )

    response.raise_for_status()

    repositories = response.json().get("repositories", [])

    print(f"\n   Accessible repositories: {len(repositories)}")

    for repository in repositories:
        print(f"   - {repository['full_name']}")

    target_found = any(
        repository["full_name"].lower()
        == TARGET_REPOSITORY.lower()
        for repository in repositories
    )

    print("\n3. Checking target repository access...")

    if target_found:
        print(f"   SUCCESS: {TARGET_REPOSITORY} is accessible.")
    else:
        print(f"   NOT FOUND: {TARGET_REPOSITORY}")
        print("   Check your GitHub App installation repository access.")

    if not target_found:
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
