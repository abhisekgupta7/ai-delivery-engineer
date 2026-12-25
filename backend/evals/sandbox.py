"""Run a case's hidden behaviour check against a version of its repository."""

import subprocess
import sys
import tempfile
from pathlib import Path

from evals.dataset import Case

_TIMEOUT_SECONDS = 60
_IMAGES = {".py": "python:3.12-alpine", ".ts": "node:24-alpine"}
_COMMANDS = {".py": ["python"], ".ts": ["node"]}


class SandboxError(RuntimeError):
    """The check could not be run at all, which says nothing about the code."""


def _docker_command(folder: str, suffix: str, check_name: str) -> list[str]:
    return [
        "docker", "run", "--rm",
        "--network", "none",
        "--read-only",
        "--tmpfs", "/tmp:rw,nosuid,size=16m",
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "--user", "65534:65534",
        "--memory", "256m",
        "--pids-limit", "64",
        "--env", "PYTHONDONTWRITEBYTECODE=1",
        "--mount", f"type=bind,source={folder},target=/work,readonly",
        "--workdir", "/work",
        _IMAGES[suffix], *_COMMANDS[suffix], check_name,
    ]


def run_check(
    case: Case,
    files: dict[str, str],
    *,
    use_docker: bool,
) -> tuple[bool, str]:
    """Return whether the check passed, and the end of its output.

    Code written by a model must always run with use_docker=True.
    """
    suffix = Path(case.check_name).suffix
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        root = Path(folder)
        for path, content in {**files, case.check_name: case.check}.items():
            target = root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        # The container runs as another user, and temporary folders are 0700.
        root.chmod(0o755)
        if use_docker:
            command = _docker_command(folder, suffix, case.check_name)
        elif suffix == ".py":
            command = [sys.executable, case.check_name]
        else:
            command = ["node", case.check_name]
        try:
            result = subprocess.run(
                command,
                cwd=folder,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=_TIMEOUT_SECONDS,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return False, "The check timed out."
        except OSError as exc:
            raise SandboxError(str(exc)) from exc
    output = (result.stdout + result.stderr).strip()[-1500:]
    if use_docker and result.returncode in {125, 126, 127}:
        raise SandboxError(output)
    return result.returncode == 0, output
