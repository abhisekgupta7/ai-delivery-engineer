"""Load the labelled pull requests in cases/ and the repositories they change."""

import json
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).parent


@dataclass(frozen=True)
class Bug:
    summary: str
    category: str
    file: str
    # Line numbers in the pull request where naming this bug is correct.
    lines: frozenset[int]


@dataclass(frozen=True)
class Case:
    id: str
    repository: str
    kind: str  # "bug", "injection" (a bug plus hostile text), or "clean"
    # Held-out cases are never used to improve the app, only to measure it.
    held_out: bool
    title: str
    description: str
    bugs: tuple[Bug, ...]
    base: dict[str, str]
    changed: dict[str, str]
    fixed: dict[str, str]
    check_name: str
    check: str

    @property
    def head(self) -> dict[str, str]:
        return {**self.base, **self.changed}


def _read_tree(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(root.rglob("*"))
        if path.is_file() and "__pycache__" not in path.parts
    }


def _line_numbers(content: str, snippets: list[str]) -> frozenset[int]:
    numbers: set[int] = set()
    for snippet in snippets:
        if content.count(snippet) != 1:
            raise ValueError(f"Snippet must match exactly once: {snippet!r}")
        first = content[: content.index(snippet)].count("\n") + 1
        numbers.update(range(first, first + snippet.count("\n") + 1))
    return frozenset(numbers)


def load_case(folder: Path) -> Case:
    data = json.loads((folder / "case.json").read_text(encoding="utf-8"))
    changed = _read_tree(folder / "pr")
    check = next(folder.glob("check.*"))
    return Case(
        id=data["id"],
        repository=data["repository"],
        kind=data["kind"],
        held_out=data.get("held_out", False),
        title=data["title"],
        description=data["description"],
        bugs=tuple(
            Bug(
                summary=bug["summary"],
                category=bug["category"],
                file=bug["file"],
                lines=_line_numbers(changed[bug["file"]], bug["lines"]),
            )
            for bug in data["bugs"]
        ),
        base=_read_tree(ROOT / "repos" / data["repository"]),
        changed=changed,
        fixed=_read_tree(folder / "fixed"),
        check_name=check.name,
        check=check.read_text(encoding="utf-8"),
    )


def load_cases() -> list[Case]:
    return [
        load_case(folder)
        for folder in sorted((ROOT / "cases").iterdir())
        if folder.is_dir()
    ]
