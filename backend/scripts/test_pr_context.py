
import asyncio
import json

from app.integrations.github.auth import get_installation_access_token
from app.integrations.github.client import GitHubClient
from app.modules.pull_requests.context_builder import (
    build_pull_request_context,
)


OWNER = "abhisekgupta7"
REPO = "everything"
PULL_NUMBER = 11


async def main() -> None:
    print("=" * 65)
    print("AI DELIVERY ENGINEER - PR CONTEXT INTEGRATION TEST")
    print("=" * 65)

    # 1. Authenticate GitHub App.
    print("\n1. Generating GitHub installation access token...")

    token_data = await get_installation_access_token()
    access_token = token_data["token"]

    print("   Authentication successful.")

    # 2. Build complete PR context.
    print(f"\n2. Building context for {OWNER}/{REPO} PR #{PULL_NUMBER}...")

    async with GitHubClient(access_token=access_token) as github:
        context = await build_pull_request_context(
            github=github,
            owner=OWNER,
            repo=REPO,
            pull_number=PULL_NUMBER,
        )

    # 3. Validate the result.
    print("\n3. Validating generated context...")

    pr = context["pull_request"]
    dependency = context["dependency_analysis"]

    assert context["schema_version"] == "2.0"
    assert pr["number"] == PULL_NUMBER
    assert dependency["status"] == "completed"
    assert dependency["commit_sha"] == pr["head_sha"]

    print("   PASS: PR metadata")
    print("   PASS: Changed files")
    print("   PASS: Repository dependency analysis")
    print("   PASS: Commit SHA consistency")

    # 4. Display results.
    print("\n4. PR DETAILS")
    print(f"   Title:       {pr['title']}")
    print(f"   State:       {pr['state']}")
    print(f"   Head SHA:    {pr['head_sha']}")
    print(f"   Base SHA:    {pr['base_sha']}")

    print("\n5. CHANGED FILES")

    for file in context["changed_files"]:
        impact = file["dependency_impact"]

        print(f"\n   {file['filename']}")
        print(f"      Status: {file['status']}")
        print(f"      Content available: {file['content'] is not None}")
        print(f"      Direct dependencies: {len(impact['direct_dependencies'])}")
        print(f"      Direct dependents: {len(impact['direct_dependents'])}")
        print(
            "      Transitive dependents: "
            f"{len(impact['transitive_dependents'])}"
        )

    print("\n6. REPOSITORY GRAPH SUMMARY")

    print(json.dumps(dependency["summary"], indent=2))

    print("\n7. RELATED FILES")
    print(f"   Candidates: {dependency['related_file_candidates']}")
    print(f"   Fetched: {dependency['related_files_fetched']}")
    print(
        "   Skipped/failed: "
        f"{dependency['related_files_skipped_or_failed']}"
    )

    print("\n8. FINAL CONTEXT SUMMARY")
    print(json.dumps(context["summary"], indent=2))

    print("\n" + "=" * 65)
    print("PR CONTEXT INTEGRATION TEST PASSED")
    print("=" * 65)


if __name__ == "__main__":
    asyncio.run(main())
