
import argparse
import asyncio
import json
from pathlib import Path

from app.integrations.github.auth import get_installation_access_token
from app.integrations.github.client import GitHubClient
from app.modules.repositories.indexer import build_repository_index


async def main():
    parser = argparse.ArgumentParser(
        description="Build a structural repository index"
    )

    parser.add_argument(
        "--snapshot",
        default="repository_abhisekgupta7_everything_snapshot.json",
        help="Path to the repository snapshot JSON",
    )

    args = parser.parse_args()

    snapshot_path = Path(args.snapshot)

    if not snapshot_path.is_file():
        raise SystemExit(
            f"Snapshot file not found: {snapshot_path}"
        )

    with snapshot_path.open("r", encoding="utf-8") as file:
        snapshot = json.load(file)

    print("=" * 60)
    print("AI DELIVERY ENGINEER - REPOSITORY INDEXER")
    print("=" * 60)

    print("\n[1/3] Generating GitHub installation token...")

    token_data = await get_installation_access_token()

    print("SUCCESS: Installation token generated.")

    async with GitHubClient(token_data["token"]) as github:

        print("\n[2/3] Building structural index...")

        index = await build_repository_index(
            github=github,
            snapshot=snapshot,
        )

        print("\n[3/3] Saving index...")

        output_path = (
            f"repository_{snapshot['repository']['owner']}_"
            f"{snapshot['repository']['name']}_index.json"
        )

        with open(output_path, "w", encoding="utf-8") as output:
            json.dump(
                index,
                output,
                indent=2,
                ensure_ascii=False,
            )

    print("\n--- INDEX SUMMARY ---")
    print(json.dumps(index["summary"], indent=2))

    print("\n--- SAMPLE INDEXED FILES ---")

    for file in index["files"][:5]:
        print(f"\nFile: {file['path']}")
        print(f"Language: {file['language']}")
        print(f"Imports: {len(file['imports'])}")
        print(f"Exports: {len(file['exports'])}")
        print(f"Declarations: {len(file['declarations'])}")

        for declaration in file["declarations"][:5]:
            print(
                f"  {declaration['kind']}: "
                f"{declaration['name']} "
                f"(line {declaration['line']})"
            )

    print(f"\nIndex saved to: {output_path}")
    print("\nSUCCESS: REPOSITORY INDEX COMPLETED")


if __name__ == "__main__":
    asyncio.run(main())
