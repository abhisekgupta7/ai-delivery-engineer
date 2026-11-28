import json
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any

from app.core.config import settings
from app.modules.repairs.schemas import PatchProposal, validate_repository_path
from app.modules.repairs.validation import verify_patch_proposal

_WORKSPACE_ID = re.compile(r"[0-9a-f]{32}\Z")


class RepairWorkspaceManager:
    def __init__(self, root: str | Path | None = None) -> None:
        configured_root = (
            Path(root)
            if root is not None
            else Path(settings.repair_workspace_root)
        )
        self.root = configured_root.expanduser().resolve()

    def workspace_path(self, workspace_id: str) -> Path:
        if not _WORKSPACE_ID.fullmatch(workspace_id):
            raise ValueError("Invalid isolated workspace identifier.")
        path = self.root / workspace_id
        if path.parent != self.root:
            raise ValueError("Workspace path is outside its root.")
        return path

    def worktree_path(self, workspace_id: str) -> Path:
        return self.workspace_path(workspace_id) / "worktree"

    def prepare(
        self,
        proposal: PatchProposal,
        base_files: dict[str, str],
    ) -> tuple[str, Path]:
        verify_patch_proposal(proposal)
        workspace_id = proposal.patch_digest[:32]
        self.root.mkdir(parents=True, exist_ok=True)
        workspace = self.workspace_path(workspace_id)
        try:
            workspace.mkdir(mode=0o700)
            for change in proposal.files:
                path = validate_repository_path(change.file_path)
                original = base_files.get(path)
                if original is None:
                    raise ValueError("Workspace is missing validated base content.")
                self._write(workspace, Path("base") / Path(*path.split("/")), original)
                self._write(
                    workspace,
                    Path("worktree") / Path(*path.split("/")),
                    change.proposed_content,
                )

            manifest = {
                "repository": proposal.repository,
                "target_ref": proposal.target_ref,
                "base_commit_sha": proposal.base_commit_sha,
                "proposal_digest": proposal.patch_digest,
                "files": [
                    {
                        "path": item.file_path,
                        "base_file_sha": item.base_file_sha,
                    }
                    for item in proposal.files
                ],
            }
            self._write(
                workspace,
                Path("repair-manifest.json"),
                json.dumps(manifest, sort_keys=True, indent=2),
            )
        except Exception:
            self.cleanup(workspace_id)
            raise
        return workspace_id, self.worktree_path(workspace_id)

    def _write(self, workspace: Path, relative: Path, content: str) -> None:
        root = workspace.resolve()
        target = workspace / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        resolved_parent = target.parent.resolve()
        try:
            resolved_parent.relative_to(root)
        except ValueError as exc:
            raise ValueError("Workspace write escaped its root.") from exc
        resolved = target.resolve(strict=False)
        try:
            resolved.relative_to(root)
        except ValueError as exc:
            raise ValueError("Workspace write escaped its root.") from exc
        descriptor, temporary = tempfile.mkstemp(
            prefix=".repair-",
            dir=resolved_parent,
        )
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as file:
                file.write(content)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, resolved)
        except Exception:
            if os.path.exists(temporary):
                os.remove(temporary)
            raise

    def cleanup(self, workspace_id: str) -> None:
        path = self.workspace_path(workspace_id)
        if path.is_symlink():
            path.unlink()
            return
        if path.exists():
            if path.parent != self.root:
                raise ValueError("Workspace cleanup escaped its root.")
            shutil.rmtree(path)
