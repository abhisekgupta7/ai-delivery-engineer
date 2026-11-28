import asyncio
import hashlib
import json
import logging
import os
from typing import Any

from pydantic import BaseModel, ConfigDict

from app.integrations.github.client import GitHubClient
from app.modules.repositories.cache import (
    InMemoryRepositoryArtifactCache,
    RepositoryArtifactCache,
    create_postgres_cache,
)
from app.modules.repositories.dependency_graph import build_dependency_graph
from app.modules.repositories.indexer import (
    build_index_document,
    build_repository_index,
    get_language,
    index_source_file,
)
from app.modules.repositories.snapshot_builder import build_repository_snapshot

logger = logging.getLogger(__name__)
_default_cache: RepositoryArtifactCache | None = None


class IncrementalIndexUnsafe(ValueError):
    pass


class RepositoryIntelligence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    repository_identity: str
    source_commit_sha: str
    strategy: str
    change_summary: dict[str, list[str]]
    snapshot: dict[str, Any]
    index: dict[str, Any]
    graph: dict[str, Any]


def repository_identity(
    owner: str,
    repo: str,
    github_repository_id: int | str | None = None,
) -> str:
    if github_repository_id is not None:
        return f"github:{github_repository_id}"
    return f"{owner.strip().lower()}/{repo.strip().lower()}"


def _default_artifact_cache() -> RepositoryArtifactCache:
    global _default_cache
    if _default_cache is None:
        database_url = os.getenv("REPOSITORY_INTELLIGENCE_DATABASE_URL")
        _default_cache = (
            create_postgres_cache(database_url)
            if database_url
            else InMemoryRepositoryArtifactCache()
        )
    return _default_cache


def _artifacts_are_consistent(
    artifacts: dict[str, Any] | None,
    repository_key: str,
    commit_sha: str,
) -> bool:
    if artifacts is None or any(
        kind not in artifacts
        for kind in ("snapshot", "index", "graph")
    ):
        return False

    snapshot = artifacts["snapshot"]
    index = artifacts["index"]
    graph = artifacts["graph"]
    return (
        snapshot.get("schema_version") == "1.1"
        and index.get("schema_version") == "1.3"
        and graph.get("schema_version") == "1.2"
        and snapshot.get("repository", {}).get("identity") == repository_key
        and snapshot.get("commit", {}).get("sha") == commit_sha
        and index.get("commit", {}).get("sha") == commit_sha
        and graph.get("commit", {}).get("sha") == commit_sha
        and index.get("repository", {}).get("identity") == repository_key
        and graph.get("repository", {}).get("identity") == repository_key
    )


def _tsconfig_digest(tsconfig: dict[str, Any] | None) -> str:
    return hashlib.sha256(
        json.dumps(
            tsconfig or {},
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()


def _change_summary(
    previous_snapshot: dict[str, Any],
    current_snapshot: dict[str, Any],
    comparison_files: list[dict[str, Any]] | None = None,
) -> dict[str, list[str]]:
    previous = {
        item["path"]: item
        for item in previous_snapshot["files"]
    }
    current = {
        item["path"]: item
        for item in current_snapshot["files"]
    }
    previous_paths = set(previous)
    current_paths = set(current)
    added = current_paths - previous_paths
    deleted = previous_paths - current_paths
    modified = {
        path
        for path in previous_paths & current_paths
        if previous[path].get("sha") != current[path].get("sha")
    }
    renamed: dict[str, str] = {}

    if comparison_files is not None:
        reported_paths: set[str] = set()
        for item in comparison_files:
            status = item.get("status")
            path = item.get("filename")
            old_path = item.get("previous_filename")
            if not isinstance(path, str):
                raise IncrementalIndexUnsafe(
                    "GitHub comparison contains a file without a path."
                )
            reported_paths.add(path)
            if status == "renamed":
                if (
                    not isinstance(old_path, str)
                    or old_path not in previous
                    or path not in current
                ):
                    raise IncrementalIndexUnsafe(
                        "GitHub reported a rename inconsistent with snapshots."
                    )
                reported_paths.add(old_path)
                renamed[path] = old_path

        expected_paths = added | deleted | modified
        if reported_paths != expected_paths | {
            path for path in renamed.values()
        }:
            raise IncrementalIndexUnsafe(
                "GitHub comparison does not cover the snapshot file changes."
            )

    unmatched_deleted = deleted - set(renamed.values())
    unmatched_added = added - set(renamed)
    old_by_sha: dict[str, list[str]] = {}
    new_by_sha: dict[str, list[str]] = {}
    for path in unmatched_deleted:
        sha = previous[path].get("sha")
        if sha:
            old_by_sha.setdefault(sha, []).append(path)
    for path in unmatched_added:
        sha = current[path].get("sha")
        if sha:
            new_by_sha.setdefault(sha, []).append(path)
    for sha, old_paths in old_by_sha.items():
        new_paths = new_by_sha.get(sha, [])
        if len(old_paths) == len(new_paths) == 1:
            renamed[new_paths[0]] = old_paths[0]

    renamed_old = set(renamed.values())
    renamed_new = set(renamed)
    return {
        "added": sorted(added - renamed_new),
        "modified": sorted(modified),
        "deleted": sorted(deleted - renamed_old),
        "renamed": sorted(
            f"{old_path} -> {new_path}"
            for new_path, old_path in renamed.items()
        ),
    }


async def build_incremental_repository_index(
    github: GitHubClient,
    previous_snapshot: dict[str, Any],
    previous_index: dict[str, Any],
    current_snapshot: dict[str, Any],
    comparison_files: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], dict[str, list[str]]]:
    previous_sha = previous_snapshot["commit"]["sha"]
    current_commit = current_snapshot["commit"]
    if current_commit.get("parent_sha") != previous_sha:
        raise IncrementalIndexUnsafe(
            "Cached index is not for the current commit's first parent."
        )
    if previous_index.get("commit", {}).get("sha") != previous_sha:
        raise IncrementalIndexUnsafe(
            "Previous snapshot and source index refer to different commits."
        )
    if (
        previous_snapshot["repository"].get("identity")
        != current_snapshot["repository"].get("identity")
        or previous_index.get("repository", {}).get("identity")
        != current_snapshot["repository"].get("identity")
    ):
        raise IncrementalIndexUnsafe(
            "Incremental inputs refer to different repositories."
        )
    if previous_index.get("schema_version") != "1.3":
        raise IncrementalIndexUnsafe("Previous index schema is incompatible.")

    changes = _change_summary(
        previous_snapshot,
        current_snapshot,
        comparison_files,
    )
    previous_indexed = {
        item["path"]: item
        for item in previous_index["files"]
    }
    old_to_new = {
        old_path: rename.split(" -> ", 1)[1]
        for rename in changes["renamed"]
        for old_path in [rename.split(" -> ", 1)[0]]
    }
    new_to_old = {new: old for old, new in old_to_new.items()}

    current_source_files = [
        item
        for item in current_snapshot["files"]
        if get_language(item["path"]) is not None
        and not item.get("is_symlink", False)
    ]
    indexed_files: list[dict[str, Any]] = []

    for item in current_source_files:
        path = item["path"]
        previous_path = new_to_old.get(path, path)
        previous_item = previous_indexed.get(previous_path)
        if previous_item and previous_item.get("sha") == item.get("sha"):
            indexed_files.append({
                **previous_item,
                "path": path,
                "sha": item["sha"],
            })
            continue

        source_text = await github.get_file_content(
            owner=current_snapshot["repository"]["owner"],
            repo=current_snapshot["repository"]["name"],
            path=path,
            ref=current_snapshot["commit"]["sha"],
        )
        indexed_files.append(
            index_source_file(path, item["sha"], source_text)
        )

    return build_index_document(current_snapshot, indexed_files), changes


async def build_repository_intelligence(
    github: GitHubClient,
    owner: str,
    repo: str,
    ref: str,
    *,
    github_repository_id: int | str | None = None,
    tsconfig: dict[str, Any] | None = None,
    cache: RepositoryArtifactCache | None = None,
) -> RepositoryIntelligence:
    """Return repository intelligence whose artifacts share one commit SHA."""
    cache = cache or _default_artifact_cache()
    repository_key = repository_identity(
        owner,
        repo,
        github_repository_id,
    )

    commit_data = await github.get_repository_commit(owner, repo, ref)
    commit_sha = commit_data["sha"]
    current_cache = await asyncio.to_thread(
        cache.get,
        repository_key,
        commit_sha,
    )
    if current_cache is not None and _artifacts_are_consistent(
        current_cache,
        repository_key,
        commit_sha,
    ):
        if (
            current_cache["graph"].get("analysis_inputs", {}).get(
                "tsconfig_sha256"
            )
            == _tsconfig_digest(tsconfig)
        ):
            return RepositoryIntelligence(
                repository_identity=repository_key,
                source_commit_sha=commit_sha,
                strategy="cache_hit",
                change_summary={
                    "added": [],
                    "modified": [],
                    "deleted": [],
                    "renamed": [],
                },
                **current_cache,
            )
    if current_cache is not None:
        await asyncio.to_thread(
            cache.invalidate,
            repository_key,
            commit_sha,
        )

    snapshot = await build_repository_snapshot(
        github=github,
        owner=owner,
        repo=repo,
        ref=commit_sha,
        commit_data=commit_data,
        repository_key=repository_key,
    )
    parent_sha = snapshot["commit"].get("parent_sha")
    parent_cache = (
        await asyncio.to_thread(
            cache.get,
            repository_key,
            parent_sha,
        )
        if isinstance(parent_sha, str)
        else None
    )

    index: dict[str, Any]
    strategy = "full"
    changes = {
        "added": [],
        "modified": [],
        "deleted": [],
        "renamed": [],
    }

    if (
        isinstance(parent_sha, str)
        and parent_cache is not None
        and _artifacts_are_consistent(
            parent_cache,
            repository_key,
            parent_sha,
        )
    ):
        try:
            comparison_files = await github.compare_commits(
                owner,
                repo,
                parent_sha,
                commit_sha,
            )
            index, changes = await build_incremental_repository_index(
                github=github,
                previous_snapshot=parent_cache["snapshot"],
                previous_index=parent_cache["index"],
                current_snapshot=snapshot,
                comparison_files=comparison_files,
            )
            strategy = "incremental"
        except Exception as exc:
            logger.warning(
                "Incremental repository indexing fell back to full rebuild",
                extra={
                    "repository": repository_key,
                    "commit_sha": commit_sha,
                    "error_category": exc.__class__.__name__,
                },
            )
            index = await build_repository_index(github, snapshot)
            changes = _change_summary(
                parent_cache["snapshot"],
                snapshot,
            )
    else:
        index = await build_repository_index(github, snapshot)

    graph = build_dependency_graph(
        repository_index=index,
        tsconfig=tsconfig or {},
        repository_snapshot=snapshot,
    )
    if (
        index.get("commit", {}).get("sha") != commit_sha
        or graph.get("commit", {}).get("sha") != commit_sha
        or snapshot.get("commit", {}).get("sha") != commit_sha
    ):
        raise ValueError("Repository intelligence artifacts have mixed commits.")

    await asyncio.to_thread(
        cache.put,
        repository_key,
        snapshot,
        index,
        graph,
    )
    return RepositoryIntelligence(
        repository_identity=repository_key,
        source_commit_sha=commit_sha,
        strategy=strategy,
        change_summary=changes,
        snapshot=snapshot,
        index=index,
        graph=graph,
    )
