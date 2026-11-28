
import asyncio
import json
from pathlib import Path

from tree_sitter_language_pack import get_parser

from app.integrations.github.auth import get_installation_access_token
from app.integrations.github.client import GitHubClient


async def main():
    snapshot_path = Path(
        "repository_abhisekgupta7_everything_snapshot.json"
    )

    with snapshot_path.open("r", encoding="utf-8") as file:
        snapshot = json.load(file)

    target = next(
        file
        for file in snapshot["files"]
        if file["path"] == "src/app/page.tsx"
    )

    token_data = await get_installation_access_token()

    async with GitHubClient(token_data["token"]) as github:
        source_text = await github.get_file_content(
            owner=snapshot["repository"]["owner"],
            repo=snapshot["repository"]["name"],
            path=target["path"],
            ref=snapshot["commit"]["sha"],
        )

    source = source_text.encode("utf-8")
    parser = get_parser("tsx")
    tree = parser.parse(source)

    print("=" * 65)
    print("TYPESCRIPT / TSX PARSING DIAGNOSTICS")
    print("=" * 65)

    print(f"File: {target['path']}")
    print(f"Commit: {snapshot['commit']['sha']}")
    print(f"Root has errors: {tree.root_node.has_error}")

    def inspect(node):
        if node.is_error or node.is_missing:
            start_line = node.start_point.row + 1
            start_col = node.start_point.column + 1
            end_line = node.end_point.row + 1

            print("\n--- PARSER ISSUE ---")
            print(f"Node type : {node.type}")
            print(f"Missing   : {node.is_missing}")
            print(f"Error     : {node.is_error}")
            print(f"Location  : line {start_line}, column {start_col}")
            print(f"End line  : {end_line}")
            print(f"Text      : {source[node.start_byte:node.end_byte][:300]!r}")

            lines = source_text.splitlines()

            for line_number in range(
                max(1, start_line - 2),
                min(len(lines), start_line + 2) + 1,
            ):
                marker = ">>" if line_number == start_line else "  "
                print(f"{marker} {line_number}: {lines[line_number - 1]}")

        for child in node.children:
            inspect(child)

    inspect(tree.root_node)

    print("\nDIAGNOSTICS COMPLETED")


if __name__ == "__main__":
    asyncio.run(main())
