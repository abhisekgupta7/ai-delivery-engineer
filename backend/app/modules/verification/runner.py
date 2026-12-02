import asyncio
import hashlib
import logging
import re
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path

from app.core.config import settings
from app.core.metrics import increment, observe
from app.modules.ci.redaction import redact_secrets, redact_and_truncate
from app.modules.verification.schemas import (
    CheckCommand,
    CheckExecutionStatus,
    CheckRunResult,
    VerificationCheckSpec,
)

logger = logging.getLogger(__name__)

_COMMANDS = {
    CheckCommand.PYTEST: ("python", ("-m", "pytest", "-q")),
    CheckCommand.PYTHON_BUILD: (
        "python",
        ("-m", "build", "--no-isolation"),
    ),
    CheckCommand.RUFF: ("ruff", ("check", ".")),
    CheckCommand.MYPY: ("mypy", (".",)),
    CheckCommand.NPM_INSTALL: (
        "npm",
        ("ci", "--offline", "--ignore-scripts", "--no-audit", "--no-fund"),
    ),
    CheckCommand.NPM_TEST: ("npm", ("test",)),
    CheckCommand.NPM_BUILD: ("npm", ("run", "build")),
    CheckCommand.NPM_LINT: ("npm", ("run", "lint")),
    CheckCommand.TSC: (
        "npm",
        ("exec", "--offline", "--", "tsc", "--noEmit"),
    ),
}

_VERSION_COMMANDS = {
    CheckCommand.PYTEST: ("python", ("-m", "pytest", "--version")),
    CheckCommand.PYTHON_BUILD: ("python", ("-m", "build", "--version")),
    CheckCommand.RUFF: ("ruff", ("--version",)),
    CheckCommand.MYPY: ("mypy", ("--version",)),
    CheckCommand.NPM_INSTALL: ("npm", ("--version",)),
    CheckCommand.NPM_TEST: ("npm", ("--version",)),
    CheckCommand.NPM_BUILD: ("npm", ("--version",)),
    CheckCommand.NPM_LINT: ("npm", ("--version",)),
    CheckCommand.TSC: (
        "npm",
        ("exec", "--offline", "--", "tsc", "--version"),
    ),
}
_ANSI_ESCAPE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_FAILURE_EVIDENCE = re.compile(
    r"(?i)(?:\bfailed\b|\berror\b|assertionerror|traceback|"
    r"^E\s|error:|fatal:|type error|cannot find module)"
)


class _CapturedProcess:
    def __init__(
        self,
        *,
        return_code: int | None,
        stdout: bytes,
        stderr: bytes,
        timed_out: bool,
        output_limit: bool,
        duration_ms: int,
        launch_error: bool = False,
    ) -> None:
        self.return_code = return_code
        self.stdout = stdout
        self.stderr = stderr
        self.timed_out = timed_out
        self.output_limit = output_limit
        self.duration_ms = duration_ms
        self.launch_error = launch_error
        self.cleanup_failed = False


class DockerCheckRunner:
    def __init__(self, docker_executable: str | None = None) -> None:
        self.docker_executable = (
            docker_executable or shutil.which("docker")
        )

    async def run(
        self,
        check: VerificationCheckSpec,
        workspace: Path,
        *,
        timeout_seconds: int,
    ) -> CheckRunResult:
        result = await asyncio.to_thread(
            self._run_sync,
            check,
            workspace,
            timeout_seconds,
        )
        increment(
            "ade_verification_checks_total",
            labels={
                "status": result.status.value,
                "category": check.category.value,
            },
        )
        observe(
            "ade_verification_check_duration_seconds",
            result.duration_ms / 1000,
            labels={"category": check.category.value},
        )
        if result.status in {
            CheckExecutionStatus.FAILED,
            CheckExecutionStatus.TIMED_OUT,
            CheckExecutionStatus.UNAVAILABLE,
        }:
            increment(
                "ade_container_failures_total",
                labels={
                    "status": result.status.value,
                    "category": check.category.value,
                },
            )
        return result

    def _run_sync(
        self,
        check: VerificationCheckSpec,
        workspace: Path,
        timeout_seconds: int,
    ) -> CheckRunResult:
        started = time.monotonic()
        deadline = started + timeout_seconds
        if self.docker_executable is None or check.image is None:
            return CheckRunResult(
                status=CheckExecutionStatus.UNAVAILABLE,
                duration_ms=0,
                output_excerpt=(
                    "A Docker runtime and digest-pinned image are required."
                ),
            )
        try:
            self._validate_runtime_config(check, workspace)
        except ValueError as exc:
            return CheckRunResult(
                status=CheckExecutionStatus.UNAVAILABLE,
                duration_ms=0,
                output_excerpt=str(exc),
            )

        setup_result = None
        if check.ecosystem == "node":
            package_manager_version = self._run_container(
                check,
                workspace,
                "npm",
                ("--version",),
                min(timeout_seconds, 20),
            )
            if not self._process_succeeded(package_manager_version):
                return self._result_from_process(
                    package_manager_version,
                    status=self._process_status(package_manager_version),
                    elapsed_ms=int((time.monotonic() - started) * 1000),
                )
            remaining = deadline - time.monotonic()
            if remaining <= 1:
                return CheckRunResult(
                    status=CheckExecutionStatus.TIMED_OUT,
                    duration_ms=int((time.monotonic() - started) * 1000),
                    tool_version=self._combined_output(
                        package_manager_version
                    ).strip()[:500],
                )
            setup_result = self._run_container(
                check,
                workspace,
                *_COMMANDS[CheckCommand.NPM_INSTALL],
                max(1, int(remaining)),
            )
            if not self._process_succeeded(setup_result):
                return self._result_from_process(
                    setup_result,
                    status=self._process_status(setup_result),
                    elapsed_ms=int((time.monotonic() - started) * 1000),
                    tool_version=self._combined_output(
                        package_manager_version
                    ).strip()[:500],
                    setup_status=self._process_status(setup_result),
                    setup_output_sha256=self._output_digest(setup_result),
                )

            if check.command == CheckCommand.TSC:
                executable, version_args = _VERSION_COMMANDS[check.command]
                version_result = self._run_container(
                    check,
                    workspace,
                    executable,
                    version_args,
                    max(1, int(deadline - time.monotonic())),
                )
                if not self._process_succeeded(version_result):
                    return self._result_from_process(
                        version_result,
                        status=self._process_status(version_result),
                        elapsed_ms=int((time.monotonic() - started) * 1000),
                        setup_status=CheckExecutionStatus.PASSED,
                        setup_output_sha256=self._output_digest(setup_result),
                    )
                version_text = self._combined_output(version_result).strip()
            else:
                version_text = self._combined_output(
                    package_manager_version
                ).strip()
        else:
            executable, version_args = _VERSION_COMMANDS[check.command]
            version_result = self._run_container(
                check,
                workspace,
                executable,
                version_args,
                min(timeout_seconds, 20),
            )
            if not self._process_succeeded(version_result):
                return self._result_from_process(
                    version_result,
                    status=self._process_status(version_result),
                    elapsed_ms=int((time.monotonic() - started) * 1000),
                )
            version_text = self._combined_output(version_result).strip()

        executable, args = _COMMANDS[check.command]
        remaining = deadline - time.monotonic()
        if remaining <= 1:
            return CheckRunResult(
                status=CheckExecutionStatus.TIMED_OUT,
                duration_ms=int((time.monotonic() - started) * 1000),
                tool_version=version_text[:500],
                setup_status=(
                    CheckExecutionStatus.PASSED
                    if setup_result is not None
                    else None
                ),
                setup_output_sha256=(
                    self._output_digest(setup_result)
                    if setup_result is not None
                    else None
                ),
            )
        result = self._run_container(
            check,
            workspace,
            executable,
            args,
            max(1, int(remaining)),
        )
        if result.timed_out:
            status = CheckExecutionStatus.TIMED_OUT
        elif result.output_limit:
            status = CheckExecutionStatus.OUTPUT_LIMIT
        elif result.launch_error:
            status = CheckExecutionStatus.UNAVAILABLE
        elif result.return_code == 0:
            status = CheckExecutionStatus.PASSED
        elif self._docker_runtime_error(result):
            status = CheckExecutionStatus.UNAVAILABLE
        else:
            status = CheckExecutionStatus.FAILED
        return self._result_from_process(
            result,
            status=status,
            elapsed_ms=int((time.monotonic() - started) * 1000),
            tool_version=version_text[:500],
            setup_status=(
                CheckExecutionStatus.PASSED
                if setup_result is not None
                else None
            ),
            setup_output_sha256=(
                self._output_digest(setup_result)
                if setup_result is not None
                else None
            ),
        )

    def _run_container(
        self,
        check: VerificationCheckSpec,
        workspace: Path,
        executable: str,
        args: tuple[str, ...],
        timeout_seconds: int,
    ) -> _CapturedProcess:
        container_name = f"ade-verify-{uuid.uuid4().hex[:24]}"
        command = self._container_argv(
            check,
            workspace,
            executable,
            args,
            container_name,
        )
        return self._capture_process(command, timeout_seconds, container_name)

    def _container_argv(
        self,
        check: VerificationCheckSpec,
        workspace: Path,
        executable: str,
        args: tuple[str, ...],
        container_name: str,
    ) -> list[str]:
        if self.docker_executable is None or check.image is None:
            raise ValueError("Docker runtime and pinned image are required.")
        if executable not in {"python", "ruff", "mypy", "npm"}:
            raise ValueError("Command executable is not allowlisted.")
        if check.command not in _COMMANDS:
            raise ValueError("Verification command is not allowlisted.")
        if not re.fullmatch(r"ade-verify-[0-9a-f]{24}", container_name):
            raise ValueError("Container name is not allowlisted.")
        if check.working_directory != "." and (
            check.working_directory.startswith("/")
            or "\\" in check.working_directory
            or ":" in check.working_directory
            or any(
                part in {"", ".", ".."}
                for part in check.working_directory.split("/")
            )
        ):
            raise ValueError("Container working directory is invalid.")
        allowed_commands = {
            _COMMANDS[check.command],
            _VERSION_COMMANDS[check.command],
        }
        if check.ecosystem == "node":
            allowed_commands.add(_COMMANDS[CheckCommand.NPM_INSTALL])
        if (executable, args) not in allowed_commands:
            raise ValueError("Verification arguments are not allowlisted.")
        if not re.fullmatch(
            r"[A-Za-z0-9./:_-]+@sha256:[0-9a-f]{64}",
            check.image,
        ):
            raise ValueError("Verification image is not digest-pinned.")
        workspace_path = str(workspace.resolve())
        if "," in workspace_path or "\n" in workspace_path:
            raise ValueError("Workspace path cannot be mounted safely.")
        workdir = "/workspace"
        if check.working_directory != ".":
            workdir += "/" + check.working_directory
        return [
            self.docker_executable,
            "run",
            "--name",
            container_name,
            "--pull=never",
            "--network=none",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges:true",
            "--pids-limit=128",
            "--memory=1g",
            "--cpus=1",
            "--ulimit=nofile=256:256",
            "--user=65532:65532",
            "--tmpfs",
            "/tmp:rw,nosuid,nodev,size=256m",
            "--env",
            "HOME=/tmp",
            "--mount",
            f"type=bind,source={workspace_path},target=/workspace",
            "--workdir",
            workdir,
            "--entrypoint",
            executable,
            check.image,
            *args,
        ]

    def _capture_process(
        self,
        command: list[str],
        timeout_seconds: int,
        container_name: str,
    ) -> _CapturedProcess:
        started = time.monotonic()
        try:
            process = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                shell=False,
            )
        except OSError:
            return _CapturedProcess(
                return_code=None,
                stdout=b"",
                stderr=b"Docker runtime could not be started.",
                timed_out=False,
                output_limit=False,
                duration_ms=0,
                launch_error=True,
            )

        buffers = {"stdout": bytearray(), "stderr": bytearray()}
        exceeded = threading.Event()
        lock = threading.Lock()
        max_bytes = settings.verification_max_output_bytes

        def drain(name: str, stream) -> None:
            while True:
                chunk = stream.read(8192)
                if not chunk:
                    return
                with lock:
                    current_size = sum(len(item) for item in buffers.values())
                    remaining = max(0, max_bytes - current_size)
                    if remaining:
                        buffers[name].extend(chunk[:remaining])
                    if len(chunk) > remaining:
                        exceeded.set()

        assert process.stdout is not None
        assert process.stderr is not None
        readers = [
            threading.Thread(
                target=drain,
                args=("stdout", process.stdout),
                daemon=True,
            ),
            threading.Thread(
                target=drain,
                args=("stderr", process.stderr),
                daemon=True,
            ),
        ]
        for reader in readers:
            reader.start()

        timed_out = False
        try:
            deadline = started + timeout_seconds
            while process.poll() is None:
                if exceeded.is_set():
                    process.terminate()
                    break
                if time.monotonic() >= deadline:
                    timed_out = True
                    process.terminate()
                    break
                time.sleep(0.05)
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=2)
        finally:
            for reader in readers:
                reader.join(timeout=2)
            process.stdout.close()
            process.stderr.close()

        result = _CapturedProcess(
            return_code=process.returncode,
            stdout=bytes(buffers["stdout"]),
            stderr=bytes(buffers["stderr"]),
            timed_out=timed_out,
            output_limit=exceeded.is_set(),
            duration_ms=int((time.monotonic() - started) * 1000),
        )
        if timed_out or result.output_limit:
            result.cleanup_failed = not self._stop_container(container_name)
        else:
            removed = self._remove_container(container_name)
            result.cleanup_failed = (
                not removed and not self._docker_runtime_error(result)
            )
        if result.cleanup_failed:
            logger.error(
                "Verification container cleanup failed",
                extra={"container_name": container_name},
            )
        return result

    def _stop_container(self, name: str) -> bool:
        if self.docker_executable is None:
            return False
        try:
            subprocess.run(
                [self.docker_executable, "kill", name],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
                shell=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        return self._remove_container(name)

    def _remove_container(self, name: str) -> bool:
        if self.docker_executable is None:
            return False
        try:
            result = subprocess.run(
                [self.docker_executable, "rm", "--force", name],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
                shell=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        return result.returncode == 0

    @staticmethod
    def _validate_runtime_config(
        check: VerificationCheckSpec,
        workspace: Path,
    ) -> None:
        if check.image is None or "@sha256:" not in check.image:
            raise ValueError("A digest-pinned verification image is required.")
        if not workspace.is_dir() or workspace.is_symlink():
            raise ValueError("Verification workspace is unavailable.")

    @staticmethod
    def _process_succeeded(process: _CapturedProcess) -> bool:
        return (
            process.return_code == 0
            and not process.timed_out
            and not process.output_limit
            and not process.launch_error
            and not process.cleanup_failed
        )

    @staticmethod
    def _process_status(process: _CapturedProcess) -> CheckExecutionStatus:
        if process.timed_out:
            return CheckExecutionStatus.TIMED_OUT
        if process.output_limit:
            return CheckExecutionStatus.OUTPUT_LIMIT
        return CheckExecutionStatus.UNAVAILABLE

    @staticmethod
    def _docker_runtime_error(process: _CapturedProcess) -> bool:
        stderr = process.stderr.decode("utf-8", errors="replace").casefold()
        return process.return_code == 125 or any(
            marker in stderr
            for marker in (
                "cannot connect to the docker daemon",
                "error during connect",
                "no such image",
                "pull access denied",
                "image operating system",
            )
        )

    @staticmethod
    def _combined_output(process: _CapturedProcess) -> str:
        return (process.stdout + b"\n" + process.stderr).decode(
            "utf-8",
            errors="replace",
        )

    @staticmethod
    def _result_from_process(
        process: _CapturedProcess,
        *,
        status: CheckExecutionStatus,
        elapsed_ms: int,
        tool_version: str | None = None,
        setup_status: CheckExecutionStatus | None = None,
        setup_output_sha256: str | None = None,
    ) -> CheckRunResult:
        output = process.stdout + b"\n" + process.stderr
        decoded = output.decode("utf-8", errors="replace")
        excerpt, _ = redact_and_truncate(
            decoded,
            min(8000, settings.verification_max_output_bytes),
        )
        normalized = _ANSI_ESCAPE.sub("", excerpt).replace("\\", "/")
        normalized = re.sub(
            r"\bin\s+\d+(?:\.\d+)?s\b",
            "in <duration>s",
            normalized,
            flags=re.IGNORECASE,
        )
        evidence = [
            line.strip()
            for line in normalized.splitlines()
            if line.strip() and _FAILURE_EVIDENCE.search(line)
        ]
        fingerprint_source = "\n".join(evidence) or normalized.strip()
        return CheckRunResult(
            status=status,
            exit_code=process.return_code,
            duration_ms=max(elapsed_ms, process.duration_ms),
            tool_version=(
                redact_secrets(tool_version)[:500]
                if tool_version is not None
                else None
            ),
            output_sha256=hashlib.sha256(output).hexdigest(),
            failure_fingerprint=hashlib.sha256(
                fingerprint_source.encode("utf-8")
            ).hexdigest(),
            output_excerpt=excerpt,
            cleanup_failed=process.cleanup_failed,
            setup_status=setup_status,
            setup_output_sha256=setup_output_sha256,
        )

    @staticmethod
    def _output_digest(process: _CapturedProcess) -> str:
        return hashlib.sha256(
            process.stdout + b"\n" + process.stderr
        ).hexdigest()
