
import argparse
import asyncio
import json

from app.integrations.github.auth import get_installation_access_token
from app.integrations.github.client import (
    GitHubAPIError,
    GitHubClient,
)
from app.modules.repositories.snapshot_builder import (
    build_repository_snapshot,
)


async def main():
    parser = argparse.ArgumentParser(
        description="Build a GitHub repository snapshot"
    )

    parser.add_argument(
        "pr_number",
        type=int,
        help="Pull Request number used to identify the target commit",
    )

    parser.add_argument(
        "--repo",
        default="abhisekgupta7/everything",
        help="Repository in owner/repo format",
    )

    args = parser.parse_args()

    if args.pr_number < 1:
        parser.error("PR number must be positive")

    if args.repo.count("/") != 1:
        parser.error("Repository must use owner/repo format")

    owner, repo = args.repo.split("/", 1)

    print("=" * 60)
    print("AI DELIVERY ENGINEER - REPOSITORY SNAPSHOT BUILDER")
    print("=" * 60)

    try:
        print("\n[1/3] Generating installation access token...")

        token_data = await get_installation_access_token()

        print("SUCCESS: Installation token generated.")

        async with GitHubClient(token_data["token"]) as github:

            print("\n[2/3] Fetching Pull Request commit...")

            pr = await github.get_pull_request(
                owner,
                repo,
                args.pr_number,
            )

            head_sha = pr["head"]["sha"]

            print(f"Repository : {owner}/{repo}")
            print(f"PR         : #{args.pr_number}")
            print(f"Head SHA   : {head_sha}")

            print("\n[3/3] Building repository snapshot...")

            snapshot = await build_repository_snapshot(
                github=github,
                owner=owner,
                repo=repo,
                ref=head_sha,
            )

            print("\n--- REPOSITORY SUMMARY ---")
            print(json.dumps(snapshot["summary"], indent=2))

            print("\n--- DIRECTORY STRUCTURE ---")

            for directory in snapshot["directories"][:50]:
                print(f"  {directory}/")

            if len(snapshot["directories"]) > 50:
                print("  ... additional directories omitted")

            print("\n--- FILES ---")

            for file in snapshot["files"][:50]:
                size = file["size"]
                size_label = (
                    f"{size} bytes"
                    if size is not None
                    else "unknown size"
                )

                print(
                    f"  {file['path']} "
                    f"({file['extension']}, {size_label})"
                )

            if len(snapshot["files"]) > 50:
                print("  ... additional files omitted")

            output_path = (
                f"repository_{owner}_{repo}_snapshot.json"
                .replace("/", "_")
            )

            with open(output_path, "w", encoding="utf-8") as output:
                json.dump(
                    snapshot,
                    output,
                    indent=2,
                    ensure_ascii=False,
                )

            print(f"\nSnapshot saved to: {output_path}")

        print("\n" + "=" * 60)
        print("SUCCESS: REPOSITORY SNAPSHOT COMPLETED")
        print("=" * 60)

    except (GitHubAPIError, KeyError, TypeError, ValueError) as exc:
        print(f"\nFAILED: {exc}")
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
