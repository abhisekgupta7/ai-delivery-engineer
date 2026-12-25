import json
from typing import Any

from app.integrations.github.client import (
    GitHubAPIError,
    GitHubClient,
    gather_bounded,
)
from app.modules.repositories.dependency_graph import get_transitive_dependents
from app.modules.repositories.service import build_repository_intelligence


def _is_source_file(
    graph: dict[str, Any],
    path: str,
) -> bool:
    node = graph.get("nodes", {}).get(path)
    return bool(node and node.get("node_type") == "source")


def _add_relationship(
    related_files: dict[str, dict[str, Any]],
    path: str,
    changed_path: str,
    relationship_type: str,
    depth: int,
) -> None:
    """
    Aggregate relationships so a related file is fetched only once,
    even when multiple changed files affect it.
    """
    if path not in related_files:
        related_files[path] = {
            "path": path,
            "relationships": [],
            "content": None,
            "content_error": None,
        }

    relationship = {
        "changed_file": changed_path,
        "type": relationship_type,
        "depth": depth,
    }

    if relationship not in related_files[path]["relationships"]:
        related_files[path]["relationships"].append(relationship)


def _build_dependency_impact(
    graph: dict[str, Any],
    changed_paths: list[str],
    max_depth: int,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """
    Build dependency impact for each changed file.

    Returns:
      1. Per-changed-file impact.
      2. Deduplicated related source files and their relationships.
    """
    edges_by_source: dict[str, list[str]] = {}

    for edge in graph.get("edges", []):
        source_path = edge.get("from")
        target_path = edge.get("to")

        if not source_path or not target_path:
            continue

        if not _is_source_file(graph, target_path):
            continue

        edges_by_source.setdefault(source_path, []).append(target_path)

    reverse_dependencies = graph.get("reverse_dependencies", {})

    impact_by_file: dict[str, dict[str, Any]] = {}
    related_files: dict[str, dict[str, Any]] = {}

    for changed_path in changed_paths:
        direct_dependencies = sorted(
            set(edges_by_source.get(changed_path, []))
        )

        direct_dependents = sorted(
            path
            for path in reverse_dependencies.get(changed_path, [])
            if _is_source_file(graph, path)
        )

        transitive_results = get_transitive_dependents(
            graph,
            [changed_path],
            max_depth=max_depth,
        )

        transitive_dependents: list[dict[str, Any]] = []

        direct_dependent_set = set(direct_dependents)

        for result in transitive_results:
            dependent_path = result["path"]
            depth = result["depth"]

            if dependent_path == changed_path:
                continue

            if dependent_path in direct_dependent_set:
                continue

            if not _is_source_file(graph, dependent_path):
                continue

            transitive_dependents.append({
                "path": dependent_path,
                "depth": depth,
            })

        impact_by_file[changed_path] = {
            "direct_dependencies": direct_dependencies,
            "direct_dependents": direct_dependents,
            "transitive_dependents": transitive_dependents,
        }

        for dependency_path in direct_dependencies:
            _add_relationship(
                related_files,
                dependency_path,
                changed_path,
                "direct_dependency",
                1,
            )

        for dependent_path in direct_dependents:
            _add_relationship(
                related_files,
                dependent_path,
                changed_path,
                "direct_dependent",
                1,
            )

        for dependent in transitive_dependents:
            _add_relationship(
                related_files,
                dependent["path"],
                changed_path,
                "transitive_dependent",
                dependent["depth"],
            )

    return impact_by_file, related_files


async def load_tsconfig_at_commit(
    github: GitHubClient,
    owner: str,
    repo: str,
    ref: str,
    *,
    allow_missing: bool = False,
) -> dict[str, Any]:
    """
    Load tsconfig.json from the exact commit being analyzed.

    This prevents alias resolution from accidentally using configuration
    from the repository's default branch or a different commit.
    """
    try:
        content = await github.get_file_content(
            owner=owner,
            repo=repo,
            path="tsconfig.json",
            ref=ref,
        )
    except GitHubAPIError as exc:
        if allow_missing and exc.status_code == 404:
            return {}
        raise

    parsed = json.loads(content)

    if not isinstance(parsed, dict):
        raise ValueError("tsconfig.json must contain a JSON object.")

    return parsed


async def _fetch_related_file_contents(
    github: GitHubClient,
    owner: str,
    repo: str,
    ref: str,
    graph: dict[str, Any],
    related_files: dict[str, dict[str, Any]],
    max_related_files: int,
    max_related_file_bytes: int,
) -> list[dict[str, Any]]:
    """
    Fetch related source files at the same commit as the PR.

    Large files are skipped to prevent oversized review contexts.
    """
    def sort_key(item: tuple[str, dict[str, Any]]) -> tuple[int, str]:
        path, relationship_data = item

        minimum_depth = min(
            (
                relationship["depth"]
                for relationship in relationship_data["relationships"]
            ),
            default=999,
        )

        return minimum_depth, path

    selected_files = sorted(
        related_files.items(),
        key=sort_key,
    )[:max_related_files]

    async def load_related_file(
        item: tuple[str, dict[str, Any]],
    ) -> dict[str, Any]:
        path, file_context = item
        node = graph.get("nodes", {}).get(path, {})
        file_size = node.get("size", 0)

        if file_size > max_related_file_bytes:
            file_context["content_error"] = (
                f"Skipped: file size ({file_size} bytes) exceeds "
                f"the {max_related_file_bytes}-byte context limit."
            )
            return file_context

        try:
            file_context["content"] = await github.get_file_content(
                owner=owner,
                repo=repo,
                path=path,
                ref=ref,
            )
        except GitHubAPIError as exc:
            file_context["content_error"] = str(exc)

        return file_context

    return await gather_bounded(load_related_file, selected_files)


def _build_static_analysis_context(
    intelligence: Any,
    changed_paths: list[str],
) -> dict[str, Any]:
    indexed_files = {
        item.get("path"): item
        for item in intelligence.index.get("files", [])
        if item.get("path")
    }
    graph_nodes = intelligence.graph.get("nodes", {})
    files = []

    for path in changed_paths:
        indexed = indexed_files.get(path)
        node = graph_nodes.get(path, {})
        if indexed is None and not node:
            continue
        files.append({
            "path": path,
            "language": indexed.get("language") if indexed else None,
            "parse_status": indexed.get("parse_status") if indexed else None,
            "syntax_diagnostics": (
                indexed.get("syntax_diagnostics", [])
                if indexed else []
            ),
            "dependencies": node.get("dependencies", []),
            "node_type": node.get("node_type"),
        })

    return {
        "source_commit_sha": intelligence.source_commit_sha,
        "strategy": intelligence.strategy,
        "files": files,
        "unsupported_source_file_count": intelligence.graph.get(
            "summary", {}
        ).get("unsupported_source_files", 0),
        "unresolved_import_count": intelligence.graph.get(
            "summary", {}
        ).get("unresolved_imports", 0),
    }


async def build_pull_request_context(
    github: GitHubClient,
    owner: str,
    repo: str,
    pull_number: int,
    *,
    max_dependency_depth: int = 5,
    max_related_files: int = 20,
    max_related_file_bytes: int = 50_000,
) -> dict[str, Any]:
    """
    Build a structured PR context containing:

    - PR metadata
    - Changed file contents and patches
    - Full PR diff
    - Repository snapshot and dependency analysis
    - Direct and transitive dependency impact
    - Related source-file contents

    All repository analysis and file retrieval use the PR head SHA.
    """

    # 1. Fetch PR metadata.
    pr = await github.get_pull_request(
        owner,
        repo,
        pull_number,
    )

    head_sha = pr["head"]["sha"]

    # 2. Fetch changed files.
    files = await github.get_pull_request_files(
        owner,
        repo,
        pull_number,
    )

    async def load_changed_file(file: dict[str, Any]) -> dict[str, Any]:
        filename = file["filename"]
        status = file["status"]

        file_context = {
            "filename": filename,
            "previous_filename": file.get("previous_filename"),
            "status": status,
            "additions": file.get("additions", 0),
            "deletions": file.get("deletions", 0),
            "changes": file.get("changes", 0),
            "patch": file.get("patch"),
            "content": None,
            "content_error": None,
        }

        if status != "removed":
            try:
                file_context["content"] = await github.get_file_content(
                    owner=owner,
                    repo=repo,
                    path=filename,
                    ref=head_sha,
                )
            except GitHubAPIError as exc:
                file_context["content_error"] = str(exc)

        return file_context

    changed_files = await gather_bounded(load_changed_file, files)

    # 3. Load TypeScript configuration at the exact PR head commit.
    tsconfig = await load_tsconfig_at_commit(
        github=github,
        owner=owner,
        repo=repo,
        ref=head_sha,
        allow_missing=True,
    )

    # 4. Retrieve commit-consistent shared repository intelligence.
    intelligence = await build_repository_intelligence(
        github=github,
        owner=owner,
        repo=repo,
        ref=head_sha,
        github_repository_id=pr["base"]["repo"]["id"],
        tsconfig=tsconfig,
    )
    if intelligence.source_commit_sha != head_sha:
        raise ValueError(
            "Repository intelligence commit does not match PR head SHA. "
            f"Expected {head_sha}, received "
            f"{intelligence.source_commit_sha}."
        )
    graph = intelligence.graph

    # 5. Calculate dependency impact for changed files.
    changed_paths = [
        file["filename"]
        for file in changed_files
    ]

    impact_by_file, related_file_candidates = _build_dependency_impact(
        graph=graph,
        changed_paths=changed_paths,
        max_depth=max_dependency_depth,
    )
    static_analysis = _build_static_analysis_context(
        intelligence=intelligence,
        changed_paths=changed_paths,
    )

    # 6. Fetch related source files at the PR head commit.
    related_files = await _fetch_related_file_contents(
        github=github,
        owner=owner,
        repo=repo,
        ref=head_sha,
        graph=graph,
        related_files=related_file_candidates,
        max_related_files=max_related_files,
        max_related_file_bytes=max_related_file_bytes,
    )

    # 7. Fetch the complete PR diff.
    diff = await github.get_pull_request_diff(
        owner,
        repo,
        pull_number,
    )

    # 8. Build normalized context.
    context = {
        "schema_version": "2.0",
        "repository": {
            "owner": owner,
            "name": repo,
            "full_name": f"{owner}/{repo}",
            "id": pr["base"]["repo"]["id"],
        },
        "pull_request": {
            "number": pr["number"],
            "title": pr["title"],
            "description": pr.get("body"),
            "state": pr["state"],
            "author": pr["user"]["login"],
            "base_branch": pr["base"]["ref"],
            "head_branch": pr["head"]["ref"],
            "base_sha": pr["base"]["sha"],
            "head_sha": head_sha,
            "url": pr["html_url"],
            "additions": pr["additions"],
            "deletions": pr["deletions"],
            "changed_files": pr["changed_files"],
        },
        "changed_files": [
            {
                **file,
                "dependency_impact": impact_by_file.get(
                    file["filename"],
                    {
                        "direct_dependencies": [],
                        "direct_dependents": [],
                        "transitive_dependents": [],
                    },
                ),
            }
            for file in changed_files
        ],
        "related_files": related_files,
        "static_analysis": static_analysis,
        "dependency_analysis": {
            "status": "completed",
            "commit_sha": head_sha,
            "strategy": intelligence.strategy,
            "change_summary": intelligence.change_summary,
            "max_depth": max_dependency_depth,
            "summary": graph["summary"],
            "changed_files_analyzed": len(changed_paths),
            "related_file_candidates": len(related_file_candidates),
            "related_files_fetched": sum(
                1
                for file in related_files
                if file["content"] is not None
            ),
            "related_files_skipped_or_failed": sum(
                1
                for file in related_files
                if file["content"] is None
            ),
            "related_files_limit": max_related_files,
            "related_file_byte_limit": max_related_file_bytes,
        },
        "diff": diff,
        "summary": {
            "total_files": len(changed_files),
            "files_with_content": sum(
                1 for file in changed_files
                if file["content"] is not None
            ),
            "files_without_content": sum(
                1
                for file in changed_files
                if file["content"] is None
                and file["status"] != "removed"
            ),
            "deleted_files": sum(
                1
                for file in changed_files
                if file["status"] == "removed"
            ),
            "related_files": len(related_files),
        },
    }

    return context