
from __future__ import annotations

import posixpath
from typing import Any


SOURCE_EXTENSIONS = (
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".mts",
    ".cts",
    ".mjs",
    ".cjs",
    ".json",
)

# TypeScript can resolve a .js import to a corresponding TypeScript file.
EXTENSION_SUBSTITUTIONS = {
    ".js": (".ts", ".tsx", ".js", ".jsx"),
    ".jsx": (".tsx", ".ts", ".jsx", ".js"),
    ".mjs": (".mts", ".mjs"),
    ".cjs": (".cts", ".cjs"),
}

PYTHON_MODULE_SUFFIXES = (".py", "/__init__.py")


def normalize_path(path: str) -> str:
    """Normalize a repository path to POSIX format."""
    normalized = posixpath.normpath(path.replace("\\", "/"))
    return normalized.removeprefix("./").lstrip("/")


def _get_candidate_paths(path: str) -> list[str]:
    """Generate TypeScript/JavaScript module resolution candidates."""
    path = normalize_path(path)
    candidates: list[str] = []

    def add(candidate: str) -> None:
        candidate = normalize_path(candidate)
        if candidate not in candidates:
            candidates.append(candidate)

    extension = posixpath.splitext(path)[1].lower()

    if extension in EXTENSION_SUBSTITUTIONS:
        for replacement in EXTENSION_SUBSTITUTIONS[extension]:
            add(path[: -len(extension)] + replacement)
    elif extension:
        add(path)
    else:
        add(path)

        for ext in SOURCE_EXTENSIONS:
            add(path + ext)

    # Directory and barrel-file resolution.
    for ext in SOURCE_EXTENSIONS:
        add(posixpath.join(path, "index" + ext))

    return candidates


def _match_path_alias(
    source: str,
    paths: dict[str, list[str]],
) -> list[tuple[str, str]]:
    """Match a module specifier against tsconfig paths patterns."""
    matches: list[tuple[str, str]] = []

    for pattern, targets in paths.items():
        if "*" in pattern:
            prefix, suffix = pattern.split("*", 1)

            if not source.startswith(prefix) or not source.endswith(suffix):
                continue

            end = len(source) - len(suffix) if suffix else len(source)
            wildcard_value = source[len(prefix):end]

            for target in targets:
                if "*" in target:
                    target_path = target.replace("*", wildcard_value, 1)
                else:
                    target_path = target

                matches.append((pattern, target_path))

        elif source == pattern:
            for target in targets:
                matches.append((pattern, target))

    # Prefer more specific alias patterns.
    matches.sort(key=lambda item: len(item[0]), reverse=True)
    return matches


def resolve_import_path(
    importer_path: str,
    import_source: str,
    known_files: set[str],
    paths: dict[str, list[str]] | None = None,
    base_url: str | None = None,
) -> dict[str, Any]:
    """
    Resolve an import to a repository file.

    Returns:
        {
            "source": str,
            "status": "resolved" | "external" | "unresolved",
            "resolved_path": str | None,
            "resolution_kind": str,
        }
    """
    paths = paths or {}
    known_files = {normalize_path(path) for path in known_files}

    def find_existing(candidate: str) -> str | None:
        for possible_path in _get_candidate_paths(candidate):
            if possible_path in known_files:
                return possible_path
        return None

    def resolved(path: str, kind: str) -> dict[str, Any]:
        return {
            "source": import_source,
            "status": "resolved",
            "resolved_path": path,
            "resolution_kind": kind,
        }

    def unresolved(kind: str) -> dict[str, Any]:
        return {
            "source": import_source,
            "status": "unresolved",
            "resolved_path": None,
            "resolution_kind": kind,
        }

    # Relative imports: ./ and ../
    if import_source.startswith("."):
        importer_directory = posixpath.dirname(
            normalize_path(importer_path)
        )
        candidate = posixpath.join(importer_directory, import_source)
        match = find_existing(candidate)

        if match:
            return resolved(match, "relative")

        return unresolved("relative")

    # TypeScript path aliases.
    alias_matches = _match_path_alias(import_source, paths)

    for _, target in alias_matches:
        target = normalize_path(target)

        if not target.startswith("../") and not target.startswith("/"):
            match = find_existing(target)
        else:
            match = None

        if match:
            return resolved(match, "alias")

    if alias_matches:
        return unresolved("alias")

    # Optional baseUrl resolution.
    if base_url:
        match = find_existing(
            posixpath.join(base_url, import_source)
        )

        if match:
            return resolved(match, "base_url")

    # Bare imports are generally npm packages or runtime modules.
    return {
        "source": import_source,
        "status": "external",
        "resolved_path": None,
        "resolution_kind": "package",
    }


def resolve_python_import_path(
    importer_path: str,
    import_source: str,
    known_files: set[str],
    *,
    relative_level: int = 0,
    imported_symbols: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Resolve Python imports against modules and package ``__init__.py`` files."""
    importer = normalize_path(importer_path)
    known = {normalize_path(path) for path in known_files}
    package_directory = posixpath.dirname(importer)

    if relative_level:
        base = package_directory
        for _ in range(relative_level - 1):
            base = posixpath.dirname(base)
        module_path = posixpath.join(base, import_source.replace(".", "/"))
        kind = "python_relative"
    else:
        module_path = import_source.replace(".", "/")
        kind = "python_absolute"

    candidates: list[str] = []
    if module_path:
        candidates.extend(
            module_path + suffix
            for suffix in PYTHON_MODULE_SUFFIXES
        )

    imported_names = [
        symbol.get("imported")
        for symbol in imported_symbols or []
        if isinstance(symbol.get("imported"), str)
        and symbol.get("imported") != "*"
    ]

    symbol_candidates: list[str] = []
    if relative_level and not import_source:
        for name in imported_names:
            submodule_path = posixpath.join(
                package_directory,
                name.replace(".", "/"),
            )
            symbol_candidates.extend(
                submodule_path + suffix
                for suffix in PYTHON_MODULE_SUFFIXES
            )
        candidates = symbol_candidates or [
            posixpath.join(package_directory, "__init__.py")
        ]

    matched_candidates: set[str] = set()
    for candidate in candidates:
        normalized = normalize_path(candidate)
        if normalized in known:
            matched_candidates.add(normalized)
        elif not relative_level:
            suffix = "/" + normalized
            matched_candidates.update(
                path for path in known if path.endswith(suffix)
            )

    if len(matched_candidates) == 1:
        return {
            "source": import_source,
            "status": "resolved",
            "resolved_path": next(iter(matched_candidates)),
            "resolution_kind": kind,
        }
    if len(matched_candidates) > 1:
        return {
            "source": import_source,
            "status": "unresolved",
            "resolved_path": None,
            "resolution_kind": "python_ambiguous",
        }

    if relative_level:
        status = "unresolved"
        resolution_kind = "python_relative"
    else:
        top_level = module_path.split("/", 1)[0] if module_path else ""
        is_repository_module = any(
            path == f"{top_level}.py"
            or path.startswith(f"{top_level}/")
            or f"/{top_level}/" in path
            or path.endswith(f"/{top_level}.py")
            for path in known
        )
        status = "unresolved" if is_repository_module else "external"
        resolution_kind = (
            "python_internal" if is_repository_module else "python_package"
        )

    return {
        "source": import_source,
        "status": status,
        "resolved_path": None,
        "resolution_kind": resolution_kind,
    }


def resolve_python_submodule_imports(
    importer_path: str,
    import_source: str,
    known_files: set[str],
    imported_symbols: list[dict[str, Any]],
    *,
    relative_level: int = 0,
) -> list[dict[str, Any]]:
    """Resolve submodules imported with ``from package import submodule``."""
    importer_directory = posixpath.dirname(normalize_path(importer_path))
    if relative_level:
        base = importer_directory
        for _ in range(relative_level - 1):
            base = posixpath.dirname(base)
    else:
        base = ""
    if import_source:
        base = posixpath.join(base, import_source.replace(".", "/"))
    known = {normalize_path(path) for path in known_files}
    results = []

    for symbol in imported_symbols:
        name = symbol.get("imported")
        if not isinstance(name, str) or name == "*":
            continue
        module_path = posixpath.join(base, name.replace(".", "/"))
        candidates = [
            normalize_path(module_path + suffix)
            for suffix in PYTHON_MODULE_SUFFIXES
        ]
        matches = {path for path in candidates if path in known}
        if not relative_level:
            for candidate in candidates:
                matches.update(
                    path
                    for path in known
                    if path.endswith("/" + candidate)
                )
        if len(matches) == 1:
            results.append({
                "source": (
                    f"{import_source}.{name}".strip(".")
                ),
                "status": "resolved",
                "resolved_path": next(iter(matches)),
                "resolution_kind": "python_submodule",
                "imported_symbol": symbol,
            })
        elif len(matches) > 1:
            results.append({
                "source": f"{import_source}.{name}".strip("."),
                "status": "unresolved",
                "resolved_path": None,
                "resolution_kind": "python_ambiguous",
                "imported_symbol": symbol,
            })

    return results


def load_tsconfig_paths(
    tsconfig: dict[str, Any],
) -> tuple[dict[str, list[str]], str | None]:
    """
    Extract compilerOptions.paths and baseUrl.

    When baseUrl is absent, paths targets are interpreted relative
    to the tsconfig directory (repository root in our current setup).
    """
    compiler_options = tsconfig.get("compilerOptions", {})

    raw_paths = compiler_options.get("paths", {})
    paths = {
        pattern: targets
        for pattern, targets in raw_paths.items()
        if isinstance(targets, list)
    }

    base_url = compiler_options.get("baseUrl")

    if base_url:
        base_url = normalize_path(base_url)

    return paths, base_url
