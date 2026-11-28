import asyncio
import hashlib
import json
from pathlib import Path
from typing import Any

from app.core.config import settings
from app.modules.repairs.schemas import PatchProposal
from app.modules.repairs.validation import is_repairable_path
from app.modules.repositories.service import build_repository_intelligence
from app.modules.verification.workspace import VerificationWorkspaceManager


class VerificationContextError(RuntimeError):
    pass


async def materialize_verification_workspace(
    github: Any,
    proposal: PatchProposal,
    manager: VerificationWorkspaceManager,
) -> dict[str, Any]:
    owner, repo = proposal.repository.split("/", 1)
    intelligence = await build_repository_intelligence(
        github=github,
        owner=owner,
        repo=repo,
        ref=proposal.base_commit_sha,
    )
    if intelligence.source_commit_sha.lower() != proposal.base_commit_sha:
        raise VerificationContextError(
            "Repository intelligence does not match the approved base commit."
        )
    snapshot = intelligence.snapshot
    snapshot_commit = snapshot.get("commit", {}).get("sha")
    repository = snapshot.get("repository", {})
    if (
        not isinstance(snapshot_commit, str)
        or snapshot_commit.lower() != proposal.base_commit_sha
        or repository.get("owner", "").casefold() != owner.casefold()
        or repository.get("name", "").casefold() != repo.casefold()
    ):
        raise VerificationContextError(
            "Repository snapshot identity or commit is inconsistent."
        )
    entries = snapshot.get("files")
    if not isinstance(entries, list):
        raise VerificationContextError(
            "Repository snapshot has no file manifest."
        )
    if any(
        not isinstance(item, dict)
        or not isinstance(item.get("path"), str)
        for item in entries
    ):
        raise VerificationContextError(
            "Repository snapshot contains an invalid file entry."
        )
    if len(entries) > settings.verification_max_files:
        raise VerificationContextError(
            "Repository file count exceeds verification limits."
        )

    eligible = [
        item
        for item in entries
        if isinstance(item, dict)
        and not item.get("is_symlink")
        and item.get("mode") != "120000"
        and isinstance(item.get("path"), str)
        and is_repairable_path(item["path"])
    ]
    declared_total = sum(
        item.get("size", 0)
        for item in eligible
        if isinstance(item.get("size"), int)
    )
    if declared_total > settings.verification_max_repository_bytes:
        raise VerificationContextError(
            "Repository size exceeds verification limits."
        )
    if any(
        not isinstance(item.get("size"), int)
        or item["size"] < 0
        or item["size"] > settings.verification_max_file_bytes
        or not isinstance(item.get("sha"), str)
        for item in eligible
    ):
        raise VerificationContextError(
            "Repository contains files outside verification limits."
        )

    semaphore = asyncio.Semaphore(8)

    async def fetch(entry: dict) -> tuple[str, bytes]:
        async with semaphore:
            path = entry["path"]
            content, returned_sha = await github.get_repository_blob(
                owner,
                repo,
                entry["sha"],
                max_bytes=settings.verification_max_file_bytes,
            )
            if returned_sha != entry["sha"].lower():
                raise VerificationContextError(
                    "GitHub blob does not match the commit snapshot."
                )
            if len(content) != entry["size"]:
                raise VerificationContextError(
                    "GitHub blob size differs from the commit snapshot."
                )
            return path, content

    fetch_tasks = [
        asyncio.create_task(fetch(item))
        for item in eligible
    ]
    try:
        blobs = dict(await asyncio.gather(*fetch_tasks))
    except BaseException:
        for task in fetch_tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*fetch_tasks, return_exceptions=True)
        raise
    (
        workspace_id,
        base_path,
        patched_path,
        base_hashes,
        patched_hashes,
        excluded_paths,
    ) = manager.create(
        proposal,
        entries,
        blobs,
    )
    source_tree_digest = hashlib.sha256(json.dumps(
        [
            {
                "path": item.get("path"),
                "sha": item.get("sha"),
                "mode": item.get("mode"),
                "size": item.get("size"),
            }
            for item in sorted(
                entries,
                key=lambda value: value.get("path", ""),
            )
        ],
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")).hexdigest()
    return {
        "workspace_id": workspace_id,
        "base_path": str(base_path),
        "patched_path": str(patched_path),
        "base_hashes": base_hashes,
        "patched_hashes": patched_hashes,
        "excluded_paths": excluded_paths,
        "source_tree_sha256": source_tree_digest,
        "repository_intelligence_strategy": intelligence.strategy,
    }
