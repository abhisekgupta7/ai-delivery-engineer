
from pathlib import PurePosixPath
from typing import Any

from app.integrations.github.client import GitHubClient


def get_file_extension(path: str) -> str:
    """
    Return a normalized file extension.
    Examples: .py, .tsx, .json, [no extension]
    """

    name = PurePosixPath(path).name
    suffix = PurePosixPath(name).suffix.lower()

    return suffix if suffix else "[no extension]"


async def build_repository_snapshot(
    github: GitHubClient,
    owner: str,
    repo: str,
    ref: str,
    commit_data: dict[str, Any] | None = None,
    repository_key: str | None = None,
) -> dict[str, Any]:
    """
    Build a metadata-only snapshot of a repository
    at a specific commit.
    """

    tree_data = await github.get_repository_tree(
        owner=owner,
        repo=repo,
        ref=ref,
        commit_data=commit_data,
    )

    files: list[dict[str, Any]] = []
    directories: list[str] = []
    submodules: list[dict[str, Any]] = []

    for entry in tree_data["tree"]:
        entry_type = entry["type"]
        path = entry["path"]

        if entry_type == "tree":
            directories.append(path)

        elif entry_type == "blob":
            files.append({
                "path": path,
                "sha": entry["sha"],
                "size": entry.get("size"),
                "mode": entry["mode"],
                "extension": get_file_extension(path),
                "is_symlink": entry["mode"] == "120000",
            })

        elif entry_type == "commit":
            submodules.append({
                "path": path,
                "sha": entry["sha"],
            })

    extension_counts: dict[str, int] = {}

    for file in files:
        extension = file["extension"]

        extension_counts[extension] = (
            extension_counts.get(extension, 0) + 1
        )

    snapshot = {
        "schema_version": "1.1",
        "repository": {
            "owner": owner,
            "name": repo,
            "full_name": f"{owner}/{repo}",
            "identity": repository_key or f"{owner.lower()}/{repo.lower()}",
        },
        "commit": {
            "sha": tree_data["commit_sha"],
            "parent_sha": tree_data.get("parent_sha"),
            "root_tree_sha": tree_data["root_tree_sha"],
        },
        "summary": {
            "total_files": len(files),
            "total_directories": len(directories),
            "total_submodules": len(submodules),
            "file_extensions": extension_counts,
        },
        "directories": sorted(directories),
        "files": sorted(
            files,
            key=lambda file: file["path"],
        ),
        "submodules": submodules,
    }

    return snapshot
