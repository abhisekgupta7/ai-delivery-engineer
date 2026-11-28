
import asyncio
import json

from app.integrations.github.auth import get_installation_access_token
from app.integrations.github.client import GitHubClient
from app.agents.review.service import review_pull_request

OWNER = "abhisekgupta7"
REPO = "everything"
PULL_NUMBER = 11


async def main():
    print("=" * 65)
    print("AI DELIVERY ENGINEER - LIVE PR REVIEW TEST")
    print("=" * 65)

    token_data = await get_installation_access_token()

    async with GitHubClient(token_data["token"]) as github:
        report, diagnostics = await review_pull_request(
            github=github,
            owner=OWNER,
            repo=REPO,
            pull_number=PULL_NUMBER,
        )

    print("\nREVIEW REPORT")
    print(json.dumps(report.model_dump(mode="json"), indent=2))

    print("\nDIAGNOSTICS")
    print(json.dumps(diagnostics, indent=2))

    print("\n" + "=" * 65)
    print("LIVE PR REVIEW TEST PASSED")
    print("=" * 65)


if __name__ == "__main__":
    asyncio.run(main())
