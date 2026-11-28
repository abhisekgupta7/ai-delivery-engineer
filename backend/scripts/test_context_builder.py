
import argparse
import asyncio
import json

from app.integrations.github.auth import get_installation_access_token
from app.integrations.github.client import GitHubClient
from app.modules.pull_requests.context_builder import (
    build_pull_request_context,
)


async def main():
    parser = argparse.ArgumentParser(
        description="Test the PR Code Context Builder"
    )

    parser.add_argument(
        "pr_number",
        type=int,
        help="Pull Request number",
    )

    parser.add_argument(
        "--repo",
        default="abhisekgupta7/everything",
    )

    args = parser.parse_args()

    if args.pr_number < 1:
        parser.error("PR number must be positive")

    if args.repo.count("/") != 1:
        parser.error("Repository must use owner/repo format")

    owner, repo = args.repo.split("/", 1)

    print("=" * 60)
    print("AI DELIVERY ENGINEER - CODE CONTEXT BUILDER")
    print("=" * 60)

    token_data = await get_installation_access_token()

    async with GitHubClient(token_data["token"]) as github:
        print("\nBuilding PR context...")

        context = await build_pull_request_context(
            github=github,
            owner=owner,
            repo=repo,
            pull_number=args.pr_number,
        )

        print("\n--- CONTEXT SUMMARY ---")
        print(json.dumps(context["summary"], indent=2))

        print("\n--- PR INFORMATION ---")
        print(json.dumps(context["pull_request"], indent=2))

        print("\n--- CHANGED FILES ---")

        for file in context["changed_files"]:
            print(f"\nFile: {file['filename']}")
            print(f"Status: {file['status']}")
            print(f"Patch available: {bool(file['patch'])}")
            print(f"Content available: {file['content'] is not None}")

            if file["content_error"]:
                print(f"Content error: {file['content_error']}")

        print("\n--- DIFF SIZE ---")
        print(f"{len(context['diff'])} characters")

        # Save a local JSON snapshot for inspection.
        output_path = f"pr_{args.pr_number}_context.json"

        with open(output_path, "w", encoding="utf-8") as output:
            json.dump(
                context,
                output,
                indent=2,
                ensure_ascii=False,
            )

        print(f"\nContext saved to: {output_path}")

    print("\n" + "=" * 60)
    print("SUCCESS: CODE CONTEXT BUILDER COMPLETED")
    print("=" * 60)


if __name__ == "__main__":
    asyncio.run(main())
