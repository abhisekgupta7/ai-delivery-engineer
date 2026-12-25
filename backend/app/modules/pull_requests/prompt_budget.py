import json
from typing import Any

_OMITTED = "[OMITTED: context limit]"
_LOCK_FILES = {
    "bun.lock",
    "cargo.lock",
    "composer.lock",
    "gemfile.lock",
    "go.sum",
    "npm-shrinkwrap.json",
    "package-lock.json",
    "pipfile.lock",
    "pnpm-lock.yaml",
    "poetry.lock",
    "uv.lock",
    "yarn.lock",
}


def _is_lock_file(path: str | None) -> bool:
    return (path or "").rsplit("/", 1)[-1].casefold() in _LOCK_FILES


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def serialize_within_budget(context: dict[str, Any], limit: int) -> str:
    """Serialize PR context, dropping the least useful text first.

    Diffs matter most, so they are only touched once lock files, related
    files, and full changed-file contents are gone. Everything dropped is
    marked, so the model can tell that its view is incomplete.
    """
    changed = [dict(file) for file in context.get("changed_files", [])]
    related = [dict(file) for file in context.get("related_files", [])]
    context = {**context, "changed_files": changed, "related_files": related}

    for file in changed:
        if _is_lock_file(file.get("filename")) and file.get("content"):
            file["content"] = "[OMITTED: generated lock file]"

    def largest_first(files: list[dict[str, Any]], key: str):
        return sorted(
            (file for file in files if file.get(key)),
            key=lambda file: len(file[key]),
            reverse=True,
        )

    lock_files = [f for f in changed if _is_lock_file(f.get("filename"))]
    source_files = [f for f in changed if f not in lock_files]
    droppable = [
        *((file, "patch") for file in largest_first(lock_files, "patch")),
        *((file, "content") for file in reversed(related)),
        *((file, "content") for file in largest_first(source_files, "content")),
        *((file, "patch") for file in largest_first(source_files, "patch")),
    ]
    serialized = _dump(context)
    for file, key in droppable:
        if len(serialized) <= limit:
            return serialized
        if file.get(key):
            file[key] = _OMITTED
            serialized = _dump(context)
    if len(serialized) <= limit:
        return serialized
    return serialized[:limit] + "[TRUNCATED]"
