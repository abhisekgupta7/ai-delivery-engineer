
import argparse
import asyncio
import os

from dotenv import load_dotenv

from app.integrations.github.auth import get_installation_access_token
from app.integrations.github.client import GitHubAPIError, GitHubClient


async def main():
    load_dotenv()

    parser = argparse.ArgumentParser(
        description="Fetch GitHub Pull Request context"
    )

    parser.add_argument(
        "pr_number",
        type=int,
        help="Pull Request number",
    )

    parser.add_argument(
        "--repo",
        default=os.getenv(
            "GITHUB_TEST_REPOSITORY",
            "abhisekgupta7/everything",
        ),
        help="Repository in owner/repo format",
    )

    args = parser.parse_args()

    if args.pr_number < 1:
        parser.error("PR number must be positive")

    if args.repo.count("/") != 1:
        parser.error("Repository must use owner/repo format")

    owner, repo = args.repo.split("/", 1)

    print("=" * 60)
    print("AI DELIVERY ENGINEER - PR CONTEXT COLLECTOR")
    print("=" * 60)

    try:
        print("\n[1/5] Generating installation access token...")

        token_data = await get_installation_access_token()
        access_token = token_data["token"]

        print("SUCCESS: Installation token generated.")

        async with GitHubClient(access_token) as github:

            # 1. Fetch PR metadata
            print("\n[2/5] Fetching Pull Request metadata...")

            pr = await github.get_pull_request(
                owner,
                repo,
                args.pr_number,
            )

            print("\n--- PULL REQUEST DETAILS ---")
            print(f"Repository : {owner}/{repo}")
            print(f"PR Number  : {pr['number']}")
            print(f"Title      : {pr['title']}")
            print(f"State      : {pr['state']}")
            print(f"Author     : {pr['user']['login']}")
            print(f"Base       : {pr['base']['ref']}")
            print(f"Head       : {pr['head']['ref']}")
            print(f"Head SHA   : {pr['head']['sha']}")
            print(f"Additions  : {pr['additions']}")
            print(f"Deletions  : {pr['deletions']}")
            print(f"Changed    : {pr['changed_files']} files")

            # 2. Fetch changed files
            print("\n[3/5] Fetching changed files...")

            files = await github.get_pull_request_files(
                owner,
                repo,
                args.pr_number,
            )

            for index, file in enumerate(files, start=1):
                print(f"\n--- CHANGED FILE {index} ---")
                print(f"Path      : {file['filename']}")
                print(f"Status    : {file['status']}")
                print(f"Additions : {file['additions']}")
                print(f"Deletions : {file['deletions']}")
                print(f"Changes   : {file['changes']}")

                patch = file.get("patch")

                if patch:
                    print("\nPatch:")
                    print(patch[:2000])

                    if len(patch) > 2000:
                        print("... patch preview truncated")
                else:
                    print("Patch unavailable.")

            # 3. Fetch complete changed-file contents
            print("\n[4/5] Fetching complete changed-file contents...")

            for file in files:
                filename = file["filename"]

                if file["status"] == "removed":
                    print(f"\nSkipping deleted file: {filename}")
                    continue

                content = await github.get_file_content(
                    owner=owner,
                    repo=repo,
                    path=filename,
                    ref=pr["head"]["sha"],
                )

                print(f"\n--- COMPLETE FILE: {filename} ---")
                print(f"Content length: {len(content)} characters")
                print(content[:3000])

                if len(content) > 3000:
                    print("... content preview truncated")

            # 4. Fetch complete PR diff
            print("\n[5/5] Fetching complete PR diff...")

            diff = await github.get_pull_request_diff(
                owner,
                repo,
                args.pr_number,
            )

            print(f"\nTotal diff size: {len(diff)} characters")
            print("\n--- DIFF PREVIEW ---")
            print(diff[:5000])

            if len(diff) > 5000:
                print("\n... remaining diff omitted from preview")

        print("\n" + "=" * 60)
        print("SUCCESS: PR context collection completed.")
        print("=" * 60)

    except (GitHubAPIError, KeyError, TypeError, ValueError) as exc:
        print(f"\nFAILED: {exc}")
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
