
import asyncio

from app.integrations.github.auth import get_installation_access_token
from app.integrations.github.client import GitHubClient
from app.agents.review.publisher import publish_review
from app.modules.reviews.schemas import (
    FindingCategory,
    FindingSeverity,
    ReviewFinding,
    ReviewReport,
)


OWNER = "abhisekgupta7"
REPO = "everything"
PULL_NUMBER = 11


async def main():
    print("WARNING: This test publishes a real GitHub review.")

    confirmation = input(
        f"Type PUBLISH to publish a review on "
        f"{OWNER}/{REPO} PR #{PULL_NUMBER}: "
    )

    if confirmation != "PUBLISH":
        print("Cancelled. No review was published.")
        return

    token_data = await get_installation_access_token()

    # This finding is intentionally not guaranteed to be valid.
    # The test only checks the publisher API when a valid changed line
    # is supplied. Do not run it until you replace the sample below
    # with a validated finding from the live PR review.
    raise RuntimeError(
        "Safety stop: use a real validated ReviewReport from "
        "test_pr_review.py before testing GitHub publishing."
    )


if __name__ == "__main__":
    asyncio.run(main())
