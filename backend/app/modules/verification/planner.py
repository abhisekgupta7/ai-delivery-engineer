import hashlib
import json
import tomllib
from pathlib import PurePosixPath

from app.core.config import settings
from app.modules.verification.schemas import (
    CheckCategory,
    CheckCommand,
    VerificationCheckSpec,
)


_NODE_CHECKS = {
    "test": (CheckCommand.NPM_TEST, CheckCategory.TEST),
    "build": (CheckCommand.NPM_BUILD, CheckCategory.BUILD),
    "lint": (CheckCommand.NPM_LINT, CheckCategory.LINT),
}


def _digest_files(files: dict[str, bytes], paths: list[str]) -> str:
    digest = hashlib.sha256()
    for path in sorted(paths):
        digest.update(path.encode("utf-8"))
        digest.update(b"\0")
        digest.update(files[path])
        digest.update(b"\0")
    return digest.hexdigest()


def _python_check_specs(files: dict[str, bytes]) -> list[VerificationCheckSpec]:
    config_paths = [
        path
        for path in (
            "pyproject.toml",
            "backend/pyproject.toml",
            "pytest.ini",
            "backend/pytest.ini",
            "setup.cfg",
            "backend/setup.cfg",
            "tox.ini",
            "backend/tox.ini",
            "requirements.txt",
            "backend/requirements.txt",
            "requirements.lock",
            "backend/requirements.lock",
            "ruff.toml",
            ".ruff.toml",
            "mypy.ini",
            "backend/mypy.ini",
        )
        if path in files
    ]
    parsed_toml: dict[str, dict] = {}
    for path in ("pyproject.toml", "backend/pyproject.toml"):
        if path in files:
            parsed_toml[path] = tomllib.loads(files[path].decode("utf-8"))

    specs: list[VerificationCheckSpec] = []
    pytest_config = next(
        (
            path
            for path in ("pytest.ini", "backend/pytest.ini")
            if path in files
        ),
        None,
    )
    if pytest_config is not None or any(
        "pytest" in data.get("tool", {})
        for data in parsed_toml.values()
    ):
        cwd = (
            str(PurePosixPath(pytest_config).parent)
            if pytest_config and "/" in pytest_config
            else "."
        )
        specs.append(VerificationCheckSpec(
            check_id="python.pytest",
            category=CheckCategory.TEST,
            command=CheckCommand.PYTEST,
            ecosystem="python",
            working_directory=cwd,
            image=settings.verification_python_image,
            manifest_digest=_digest_files(files, config_paths),
        ))

    if any("build-system" in data for data in parsed_toml.values()):
        specs.append(VerificationCheckSpec(
            check_id="python.build",
            category=CheckCategory.BUILD,
            command=CheckCommand.PYTHON_BUILD,
            ecosystem="python",
            working_directory=".",
            image=settings.verification_python_image,
            manifest_digest=_digest_files(files, config_paths),
        ))

    has_ruff = (
        "ruff.toml" in files
        or ".ruff.toml" in files
        or any("ruff" in data.get("tool", {}) for data in parsed_toml.values())
    )
    if has_ruff:
        specs.append(VerificationCheckSpec(
            check_id="python.ruff",
            category=CheckCategory.LINT,
            command=CheckCommand.RUFF,
            ecosystem="python",
            image=settings.verification_python_image,
            manifest_digest=_digest_files(files, config_paths),
        ))

    has_mypy = (
        any("mypy" in data.get("tool", {}) for data in parsed_toml.values())
        or "mypy.ini" in files
        or "backend/mypy.ini" in files
    )
    if has_mypy:
        specs.append(VerificationCheckSpec(
            check_id="python.mypy",
            category=CheckCategory.TYPE_CHECK,
            command=CheckCommand.MYPY,
            ecosystem="python",
            image=settings.verification_python_image,
            manifest_digest=_digest_files(files, config_paths),
        ))
    return specs


def _node_check_specs(files: dict[str, bytes]) -> list[VerificationCheckSpec]:
    specs: list[VerificationCheckSpec] = []
    package_files = sorted(
        path
        for path in files
        if PurePosixPath(path).name == "package.json"
    )
    for package_path in package_files:
        package_dir = str(PurePosixPath(package_path).parent)
        if package_dir == ".":
            package_dir = ""
        lock_path = (
            f"{package_dir}/package-lock.json"
            if package_dir
            else "package-lock.json"
        )
        if lock_path not in files:
            continue
        package = json.loads(files[package_path].decode("utf-8"))
        scripts = package.get("scripts", {})
        if not isinstance(scripts, dict):
            continue
        manifest_digest = _digest_files(files, [package_path, lock_path])
        prefix = package_dir.replace("/", ".") or "root"
        for script, (command, category) in _NODE_CHECKS.items():
            if script not in scripts:
                continue
            specs.append(VerificationCheckSpec(
                check_id=f"node.{prefix}.{script}",
                category=category,
                command=command,
                ecosystem="node",
                working_directory=package_dir or ".",
                image=settings.verification_node_image,
                manifest_digest=manifest_digest,
            ))
        tsconfig_path = (
            f"{package_dir}/tsconfig.json"
            if package_dir
            else "tsconfig.json"
        )
        if tsconfig_path in files:
            specs.append(VerificationCheckSpec(
                check_id=f"node.{prefix}.typescript",
                category=CheckCategory.TYPE_CHECK,
                command=CheckCommand.TSC,
                ecosystem="node",
                working_directory=package_dir or ".",
                image=settings.verification_node_image,
                manifest_digest=_digest_files(
                    files,
                    [package_path, lock_path, tsconfig_path],
                ),
            ))
    return specs


def plan_verification_checks(
    files: dict[str, bytes],
) -> list[VerificationCheckSpec]:
    return _python_check_specs(files) + _node_check_specs(files)


def merge_verification_plans(
    baseline: list[VerificationCheckSpec],
    patched: list[VerificationCheckSpec],
) -> list[VerificationCheckSpec]:
    baseline_by_id = {spec.check_id: spec for spec in baseline}
    patched_by_id = {spec.check_id: spec for spec in patched}
    merged: list[VerificationCheckSpec] = []
    for check_id in sorted(set(baseline_by_id) | set(patched_by_id)):
        base = baseline_by_id.get(check_id)
        patch = patched_by_id.get(check_id)
        exemplar = base or patch
        assert exemplar is not None
        if base is not None and patch is not None and (
            base.command != patch.command
            or base.category != patch.category
            or base.ecosystem != patch.ecosystem
            or base.working_directory != patch.working_directory
        ):
            raise ValueError(
                "A project configuration change altered a check definition."
            )
        merged.append(exemplar.model_copy(update={
            "baseline_enabled": base is not None,
            "patched_enabled": patch is not None,
            "patched_manifest_digest": (
                patch.manifest_digest if patch is not None else None
            ),
        }))
    return merged
