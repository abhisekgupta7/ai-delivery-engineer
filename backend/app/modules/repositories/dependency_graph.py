
from __future__ import annotations

import hashlib
import json
import posixpath
from collections import defaultdict, deque
from typing import Any

from app.modules.repositories.dependency_resolver import (
    load_tsconfig_paths,
    normalize_path,
    resolve_import_path,
    resolve_python_import_path,
    resolve_python_submodule_imports,
)
from app.modules.repositories.indexer import (
    UNSUPPORTED_SOURCE_EXTENSIONS,
    get_language,
)


def get_file_category(path: str) -> str:
    extension = posixpath.splitext(path)[1].lower()

    categories = {
        "source": {
            ".ts", ".tsx", ".js", ".jsx",
            ".mts", ".cts", ".mjs", ".cjs", ".py",
        },
        "style": {".css", ".scss", ".sass", ".less"},
        "image": {
            ".png", ".jpg", ".jpeg", ".webp",
            ".gif", ".ico", ".svg",
        },
        "document": {".md", ".mdx", ".txt", ".pdf"},
        "configuration": {".json", ".yaml", ".yml", ".toml", ".xml"},
        "database": {".sql"},
    }

    for category, extensions in categories.items():
        if extension in extensions:
            return category

    return "other"


def get_commit_sha(metadata: Any) -> str | None:
    if isinstance(metadata, dict):
        return metadata.get("sha")

    if isinstance(metadata, str):
        return metadata

    return None


def build_dependency_graph(
    repository_index: dict[str, Any],
    tsconfig: dict[str, Any],
    repository_snapshot: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Build a complete repository dependency graph.

    The structural index supplies source-code imports.
    The repository snapshot supplies the complete tracked-file inventory.

    Every tracked file becomes a node, including styles, images,
    configuration files, and other non-source assets.
    """

    indexed_files = repository_index.get("files", [])
    tsconfig_digest = hashlib.sha256(
        json.dumps(
            tsconfig,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()

    snapshot_files = (
        repository_snapshot.get("files", [])
        if repository_snapshot
        else []
    )

    # Validate that both inputs represent the same repository commit.
    if repository_snapshot:
        index_commit = get_commit_sha(
            repository_index.get("commit")
        )
        snapshot_commit = get_commit_sha(
            repository_snapshot.get("commit")
        )

        if index_commit != snapshot_commit:
            raise ValueError(
                "Repository index and snapshot commit mismatch: "
                f"index={index_commit}, snapshot={snapshot_commit}"
            )

        index_repository = repository_index.get("repository", {})
        snapshot_repository = repository_snapshot.get("repository", {})

        if (
            index_repository.get("full_name")
            != snapshot_repository.get("full_name")
        ):
            raise ValueError(
                "Repository index and snapshot refer to different repositories."
            )
        index_identity = index_repository.get("identity")
        snapshot_identity = snapshot_repository.get("identity")
        if (
            index_identity is not None
            and snapshot_identity is not None
            and index_identity != snapshot_identity
        ):
            raise ValueError(
                "Repository index and snapshot identities do not match."
            )

    indexed_by_path = {
        normalize_path(file["path"]): file
        for file in indexed_files
        if file.get("path")
    }

    snapshot_by_path = {
        normalize_path(file["path"]): file
        for file in snapshot_files
        if file.get("path")
    }

    if repository_snapshot:
        expected_source_paths = {
            normalize_path(file["path"])
            for file in snapshot_files
            if get_language(file["path"]) is not None
            and not file.get("is_symlink", False)
        }
        if set(indexed_by_path) != expected_source_paths:
            raise ValueError(
                "Repository index does not cover the snapshot's supported "
                "source files."
            )

    # Include all tracked files when resolving imports.
    known_files = set(indexed_by_path) | set(snapshot_by_path)

    paths, base_url = load_tsconfig_paths(tsconfig)

    nodes: dict[str, dict[str, Any]] = {}
    edges: list[dict[str, Any]] = []

    reverse_dependencies: dict[str, set[str]] = defaultdict(set)

    counts = {
        "resolved": 0,
        "external": 0,
        "unresolved": 0,
    }

    # First create nodes for every file in the snapshot.
    for path, snapshot_file in sorted(snapshot_by_path.items()):
        extension = posixpath.splitext(path)[1].lower()
        unsupported_source = extension in UNSUPPORTED_SOURCE_EXTENSIONS
        nodes[path] = {
            "path": path,
            "sha": snapshot_file.get("sha"),
            "size": snapshot_file.get("size"),
            "mode": snapshot_file.get("mode"),
            "extension": snapshot_file.get("extension"),
            "is_symlink": snapshot_file.get("is_symlink", False),
            "node_type": (
                "unsupported_source" if unsupported_source else "asset"
            ),
            "file_category": (
                "source" if unsupported_source else get_file_category(path)
            ),
            "dependencies": [],
        }

    # Enrich indexed source files with their structural metadata.
    for path, indexed_file in sorted(indexed_by_path.items()):
        snapshot_file = snapshot_by_path.get(path)

        index_sha = indexed_file.get("sha")
        snapshot_sha = (
            snapshot_file.get("sha")
            if snapshot_file
            else None
        )

        if index_sha and snapshot_sha and index_sha != snapshot_sha:
            raise ValueError(
                f"File SHA mismatch for {path}: "
                f"index={index_sha}, snapshot={snapshot_sha}"
            )

        nodes[path] = {
            **nodes.get(path, {}),
            "path": path,
            "sha": index_sha or snapshot_sha,
            "size": (
                snapshot_file.get("size")
                if snapshot_file
                else indexed_file.get("size")
            ),
            "mode": (
                snapshot_file.get("mode")
                if snapshot_file
                else None
            ),
            "extension": (
                snapshot_file.get("extension")
                if snapshot_file
                else None
            ),
            "is_symlink": (
                snapshot_file.get("is_symlink", False)
                if snapshot_file
                else False
            ),
            "node_type": "source",
            "file_category": "source",
            "language": indexed_file.get("language"),
            "dependencies": [],
        }

    # Resolve imports for every indexed source file.
    for importer_path, indexed_file in sorted(indexed_by_path.items()):
        dependencies = []

        for imported in indexed_file.get("imports", []):
            source = imported.get("source")

            is_python_relative_import = (
                indexed_file.get("language") == "python"
                and imported.get("relative_level", 0) > 0
            )
            if not source and not is_python_relative_import:
                continue

            if indexed_file.get("language") == "python":
                resolution = resolve_python_import_path(
                    importer_path=importer_path,
                    import_source=source,
                    known_files=known_files,
                    relative_level=imported.get("relative_level", 0),
                    imported_symbols=imported.get("imported_symbols", []),
                )
                resolutions = [resolution]
                if imported.get("import_kind") == "python_from":
                    submodule_resolutions = resolve_python_submodule_imports(
                        importer_path=importer_path,
                        import_source=source,
                        known_files=known_files,
                        imported_symbols=imported.get("imported_symbols", []),
                        relative_level=imported.get("relative_level", 0),
                    )
                    known_results = {
                        (item.get("status"), item.get("resolved_path"))
                        for item in resolutions
                    }
                    for item in submodule_resolutions:
                        key = (item.get("status"), item.get("resolved_path"))
                        if key not in known_results:
                            resolutions.append(item)
                            known_results.add(key)
            else:
                resolutions = [resolve_import_path(
                    importer_path=importer_path,
                    import_source=source,
                    known_files=known_files,
                    paths=paths,
                    base_url=base_url,
                )]

            for resolution in resolutions:
                status = resolution["status"]
                counts[status] += 1
                target_path = resolution.get("resolved_path")
                target_node = nodes.get(target_path) if target_path else None
                dependency = {
                    "source": resolution.get("source", source),
                    "status": status,
                    "resolved_path": target_path,
                    "resolution_kind": resolution["resolution_kind"],
                    "resolved_target_type": (
                        target_node["node_type"]
                        if target_node
                        else None
                    ),
                    "import_kind": imported.get("import_kind"),
                    "relative_level": imported.get("relative_level", 0),
                    "imported_symbols": (
                        [resolution["imported_symbol"]]
                        if resolution.get("imported_symbol")
                        else imported.get("imported_symbols", [])
                    ),
                    "line": imported.get("line"),
                }
                dependencies.append(dependency)

                if status == "resolved" and target_path:
                    reverse_dependencies[target_path].add(importer_path)
                    edges.append({
                        "from": importer_path,
                        "to": target_path,
                        "source": resolution.get("source", source),
                        "line": imported.get("line"),
                        "target_type": (
                            target_node["node_type"]
                            if target_node
                            else None
                        ),
                    })

        nodes[importer_path]["dependencies"] = dependencies

    normalized_reverse = {
        path: sorted(dependents)
        for path, dependents in sorted(reverse_dependencies.items())
    }

    source_file_count = sum(
        node["node_type"] == "source"
        for node in nodes.values()
    )

    category_counts: dict[str, int] = defaultdict(int)

    for node in nodes.values():
        category_counts[node["file_category"]] += 1

    return {
        "schema_version": "1.2",
        "repository": repository_index.get("repository"),
        "commit": repository_index.get("commit"),
        "analysis_inputs": {"tsconfig_sha256": tsconfig_digest},
        "summary": {
            "total_files": len(nodes),
            "source_files": source_file_count,
            "asset_files": sum(
                node["node_type"] == "asset"
                for node in nodes.values()
            ),
            "unsupported_source_files": sum(
                node["node_type"] == "unsupported_source"
                for node in nodes.values()
            ),
            "files_by_category": dict(sorted(category_counts.items())),
            "total_imports": sum(counts.values()),
            "resolved_imports": counts["resolved"],
            "external_imports": counts["external"],
            "unresolved_imports": counts["unresolved"],
            "internal_edges": len(edges),
            "files_with_dependents": len(normalized_reverse),
        },
        "nodes": nodes,
        "edges": edges,
        "reverse_dependencies": normalized_reverse,
    }


def get_transitive_dependents(
    graph: dict[str, Any],
    changed_paths: list[str],
    max_depth: int = 5,
) -> list[dict[str, Any]]:
    """
    Find files that transitively depend on changed files.

    Depth 1 = direct dependents.
    Depth 2 = dependents of direct dependents.

    Changed files are excluded from results, even when cycles exist.
    """

    if max_depth <= 0:
        return []

    reverse_dependencies = graph.get("reverse_dependencies", {})

    visited = {
        normalize_path(path)
        for path in changed_paths
    }

    queue = deque(
        (path, 0)
        for path in sorted(visited)
    )

    results = []

    while queue:
        current_path, depth = queue.popleft()

        if depth >= max_depth:
            continue

        for dependent in reverse_dependencies.get(current_path, []):
            dependent = normalize_path(dependent)

            if dependent in visited:
                continue

            visited.add(dependent)

            results.append({
                "path": dependent,
                "depends_on": current_path,
                "depth": depth + 1,
            })

            queue.append((dependent, depth + 1))

    return results
