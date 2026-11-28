import hashlib
import os
import re
import shutil
import stat
import tempfile
import uuid
from pathlib import Path, PurePosixPath

from app.core.config import settings
from app.modules.ci.redaction import redact_secrets
from app.modules.repairs.schemas import (
    PatchProposal,
    validate_repository_path,
)
from app.modules.repairs.validation import (
    RepairValidationError,
    is_repairable_path,
    make_unified_diff,
    verify_patch_proposal,
)

_WORKSPACE_NAME = re.compile(r"[0-9a-f]{32}\Z")


class VerificationWorkspaceError(RuntimeError):
    pass


class VerificationWorkspaceManager:
    def __init__(self, root: str | Path | None = None) -> None:
        configured = (
            Path(root)
            if root is not None
            else Path(settings.verification_workspace_root)
        )
        self.root = configured.expanduser().resolve()

    def create(
        self,
        proposal: PatchProposal,
        snapshot_files: list[dict],
        blobs: dict[str, bytes],
    ) -> tuple[str, Path, Path, dict[str, str], dict[str, str], list[str]]:
        verify_patch_proposal(proposal)
        self.root.mkdir(parents=True, exist_ok=True)
        os.chmod(self.root, 0o700)
        workspace_id = uuid.uuid4().hex
        workspace = self._workspace_path(workspace_id)
        base = workspace / "base"
        patched = workspace / "patched"
        excluded_paths: list[str] = []
        source_hashes: dict[str, str] = {}
        casefolded_paths: set[str] = set()
        total_bytes = 0

        try:
            base.mkdir(parents=True, mode=0o700)
            patched.mkdir(mode=0o700)
            if len(snapshot_files) > settings.verification_max_files:
                raise VerificationWorkspaceError(
                    "Repository file count exceeds verification limits."
                )
            for entry in snapshot_files:
                path = entry.get("path")
                if not isinstance(path, str):
                    raise VerificationWorkspaceError(
                        "Repository snapshot contains an invalid path."
                    )
                if entry.get("is_symlink") or entry.get("mode") == "120000":
                    excluded_paths.append(self._safe_path(path))
                    continue
                if not is_repairable_path(path):
                    excluded_paths.append(self._safe_path(path))
                    continue
                folded_path = path.casefold()
                if folded_path in casefolded_paths:
                    raise VerificationWorkspaceError(
                        "Repository contains paths that collide on this host."
                    )
                casefolded_paths.add(folded_path)
                content = blobs.get(path)
                expected_sha = entry.get("sha")
                if (
                    not isinstance(content, bytes)
                    or not isinstance(expected_sha, str)
                    or self._git_blob_sha(content) != expected_sha.lower()
                ):
                    raise VerificationWorkspaceError(
                        "Repository blob does not match the commit snapshot."
                    )
                if len(content) > settings.verification_max_file_bytes:
                    raise VerificationWorkspaceError(
                        "Repository file exceeds verification limits."
                    )
                total_bytes += len(content)
                if total_bytes > settings.verification_max_repository_bytes:
                    raise VerificationWorkspaceError(
                        "Repository size exceeds verification limits."
                    )
                decoded_content = content.decode("utf-8", errors="ignore")
                if redact_secrets(decoded_content) != decoded_content:
                    excluded_paths.append(self._safe_path(path))
                    continue
                self._write(base, path, content)
                if entry.get("mode") == "100755":
                    os.chmod(
                        base.joinpath(*PurePosixPath(path).parts),
                        0o755,
                    )
                source_hashes[path] = hashlib.sha256(content).hexdigest()

            if not source_hashes:
                raise VerificationWorkspaceError(
                    "Repository has no eligible files to verify."
                )
            shutil.copytree(base, patched, dirs_exist_ok=True)
            for change in proposal.files:
                base_bytes = self._read(base, change.file_path)
                if self._git_blob_sha(base_bytes) != change.base_file_sha:
                    raise RepairValidationError(
                        "Patch base file SHA does not match the source commit."
                    )
                original = base_bytes.decode("utf-8")
                if make_unified_diff(
                    change.file_path,
                    original,
                    change.proposed_content,
                ) != change.unified_diff:
                    raise RepairValidationError(
                        "Approved patch diff does not match its content."
                    )
                patched_bytes = change.proposed_content.encode("utf-8")
                self._write(patched, change.file_path, patched_bytes)
                if any(
                    entry.get("path") == change.file_path
                    and entry.get("mode") == "100755"
                    for entry in snapshot_files
                ):
                    os.chmod(
                        patched.joinpath(
                            *PurePosixPath(change.file_path).parts
                        ),
                        0o755,
                    )
            patched_hashes = dict(source_hashes)
            for change in proposal.files:
                patched_hashes[change.file_path] = hashlib.sha256(
                    change.proposed_content.encode("utf-8")
                ).hexdigest()
            return (
                workspace_id,
                base,
                patched,
                source_hashes,
                patched_hashes,
                sorted(set(excluded_paths)),
            )
        except Exception:
            self.cleanup(workspace_id)
            raise

    def create_check_workspace(
        self,
        workspace_id: str,
        template: Path,
    ) -> Path:
        root = self._workspace_path(workspace_id)
        if not template.resolve().is_relative_to(root):
            raise VerificationWorkspaceError(
                "Verification template is outside its workspace."
            )
        scratch = root / "checks" / uuid.uuid4().hex
        scratch.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(template, scratch)
        os.chmod(scratch, 0o777)
        for current, directories, files in os.walk(scratch):
            current_path = Path(current)
            os.chmod(current_path, 0o777)
            for name in files:
                path = current_path / name
                if path.is_symlink():
                    continue
                current_mode = stat.S_IMODE(path.stat().st_mode)
                os.chmod(path, current_mode | 0o666)
        return scratch

    def check_integrity(
        self,
        workspace: Path,
        expected_hashes: dict[str, str],
    ) -> list[str]:
        changed: list[str] = []
        root = workspace.resolve()
        for path, expected_hash in expected_hashes.items():
            target = root.joinpath(*PurePosixPath(path).parts)
            current = root
            has_symlink_component = False
            for part in PurePosixPath(path).parts:
                current = current / part
                if current.is_symlink():
                    has_symlink_component = True
                    break
            try:
                target.resolve(strict=True).relative_to(root)
            except (OSError, ValueError):
                changed.append(path)
                continue
            if has_symlink_component or not target.is_file():
                changed.append(path)
                continue
            digest = hashlib.sha256(target.read_bytes()).hexdigest()
            if digest != expected_hash:
                changed.append(path)
        return changed

    def cleanup(self, workspace_id: str) -> None:
        path = self._workspace_path(workspace_id)
        if path.is_symlink():
            path.unlink()
        elif path.exists():
            shutil.rmtree(path)

    def _workspace_path(self, workspace_id: str) -> Path:
        if not _WORKSPACE_NAME.fullmatch(workspace_id):
            raise ValueError("Invalid verification workspace identifier.")
        path = self.root / workspace_id
        if path.parent != self.root:
            raise ValueError("Verification workspace is outside its root.")
        return path

    @staticmethod
    def _git_blob_sha(content: bytes) -> str:
        header = b"blob " + str(len(content)).encode("ascii") + b"\0"
        return hashlib.sha1(header + content).hexdigest()

    @staticmethod
    def _safe_path(path: str) -> str:
        if any(ord(char) < 32 or ord(char) == 127 for char in path):
            return "[UNSAFE_PATH]"
        if redact_secrets(path) != path:
            return "[REDACTED_PATH]"
        return path[:500]

    @staticmethod
    def _write(root: Path, repository_path: str, content: bytes) -> None:
        validate_repository_path(repository_path)
        target = root.joinpath(*PurePosixPath(repository_path).parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        resolved_parent = target.parent.resolve()
        try:
            resolved_parent.relative_to(root.resolve())
        except ValueError as exc:
            raise VerificationWorkspaceError(
                "Repository path escaped verification workspace."
            ) from exc
        temporary_fd, temporary_path = tempfile.mkstemp(
            prefix=".verify-",
            dir=resolved_parent,
        )
        try:
            with os.fdopen(temporary_fd, "wb") as file:
                file.write(content)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary_path, target)
        except Exception:
            if os.path.exists(temporary_path):
                os.remove(temporary_path)
            raise

    @staticmethod
    def _read(root: Path, repository_path: str) -> bytes:
        validate_repository_path(repository_path)
        target = root.joinpath(*PurePosixPath(repository_path).parts)
        resolved = target.resolve(strict=True)
        try:
            resolved.relative_to(root.resolve())
        except ValueError as exc:
            raise VerificationWorkspaceError(
                "Repository path escaped verification workspace."
            ) from exc
        return resolved.read_bytes()
