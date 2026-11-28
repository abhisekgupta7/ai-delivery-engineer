import ast
import re
from collections import Counter
from typing import Any

from app.modules.code_quality.schemas import (
    CodeQualityCategory,
    CodeQualityFinding,
    CodeQualitySeverity,
    FindingSource,
    StaticQualityAnalysis,
)
from app.modules.pull_requests.diff_utils import extract_added_lines


_PLACEHOLDER_PATTERN = re.compile(
    r"(?:#|//|/\*|\*)\s*(?:TODO|FIXME|XXX|IMPLEMENT\s+ME)\b"
    r"|NotImplementedError\s*\(",
    re.IGNORECASE,
)
_COMPLEXITY_LIMIT = 10
_BRANCH_NODES = (
    ast.If,
    ast.For,
    ast.AsyncFor,
    ast.While,
    ast.IfExp,
    ast.ExceptHandler,
    ast.Assert,
    ast.comprehension,
)


def _finding(
    *,
    title: str,
    category: CodeQualityCategory,
    severity: CodeQualitySeverity,
    file_path: str,
    line: int,
    evidence: str,
    explanation: str,
    recommendation: str,
    rule_id: str,
) -> CodeQualityFinding:
    return CodeQualityFinding(
        title=title,
        category=category,
        severity=severity,
        confidence=1.0,
        file_path=file_path,
        line=line,
        evidence=evidence,
        explanation=explanation,
        recommendation=recommendation,
        source=FindingSource.STATIC,
        rule_id=rule_id,
    )


def _function_complexity(function: ast.FunctionDef | ast.AsyncFunctionDef) -> int:
    complexity = 1
    pending = list(function.body)

    while pending:
        node = pending.pop()
        if isinstance(
            node,
            (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda),
        ):
            continue
        if isinstance(node, _BRANCH_NODES):
            complexity += 1
        if isinstance(node, ast.BoolOp):
            complexity += max(0, len(node.values) - 1)
        pending.extend(ast.iter_child_nodes(node))

    return complexity


def _python_findings(
    *,
    path: str,
    content: str,
    added_lines: dict[int, str],
) -> list[CodeQualityFinding]:
    try:
        tree = ast.parse(content, filename=path)
    except SyntaxError:
        return []

    if path.endswith("/__init__.py") or path == "__init__.py":
        skip_unused_imports = True
    else:
        skip_unused_imports = False

    findings: list[CodeQualityFinding] = []
    loaded_names = {
        node.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
    }
    for node in ast.walk(tree):
        if (
            isinstance(node, (ast.Assign, ast.AnnAssign))
            and any(
                isinstance(target, ast.Name) and target.id == "__all__"
                for target in (
                    node.targets
                    if isinstance(node, ast.Assign)
                    else [node.target]
                )
            )
        ):
            exported = node.value
            if isinstance(exported, (ast.List, ast.Tuple, ast.Set)):
                loaded_names.update(
                    item.value
                    for item in exported.elts
                    if isinstance(item, ast.Constant)
                    and isinstance(item.value, str)
                )

    if not skip_unused_imports:
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports = [
                    (alias.asname or alias.name.split(".", 1)[0], alias.name)
                    for alias in node.names
                ]
            elif isinstance(node, ast.ImportFrom):
                if node.module == "__future__":
                    continue
                imports = [
                    (alias.asname or alias.name, alias.name)
                    for alias in node.names
                    if alias.name != "*"
                ]
            else:
                continue

            source_line = added_lines.get(node.lineno)
            if source_line is None:
                continue

            for binding, imported_name in imports:
                if binding in loaded_names:
                    continue
                findings.append(_finding(
                    title=f"Unused import: {imported_name}",
                    category=CodeQualityCategory.MAINTAINABILITY,
                    severity=CodeQualitySeverity.LOW,
                    file_path=path,
                    line=node.lineno,
                    evidence=source_line,
                    explanation=(
                        f"The imported name '{imported_name}' is not used "
                        "in this Python file."
                    ),
                    recommendation=(
                        "Remove the import or use it if the dependency is "
                        "required."
                    ),
                    rule_id="python.unused_import",
                ))

    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        complexity = _function_complexity(node)
        end_line = getattr(node, "end_lineno", node.lineno)
        changed_lines = [
            line for line in added_lines
            if node.lineno <= line <= end_line
        ]
        if complexity <= _COMPLEXITY_LIMIT or not changed_lines:
            continue
        line = min(changed_lines)
        findings.append(_finding(
            title=f"High cyclomatic complexity in {node.name}",
            category=CodeQualityCategory.COMPLEXITY,
            severity=CodeQualitySeverity.MEDIUM,
            file_path=path,
            line=line,
            evidence=added_lines[line],
            explanation=(
                f"The function has an estimated cyclomatic complexity of "
                f"{complexity}, exceeding the configured threshold of "
                f"{_COMPLEXITY_LIMIT}."
            ),
            recommendation=(
                "Reduce branching by extracting cohesive helpers or "
                "simplifying conditional paths."
            ),
            rule_id="python.high_complexity",
        ))

    return findings


def analyze_code_quality(context: dict[str, Any]) -> StaticQualityAnalysis:
    """Run provider-independent deterministic checks on changed PR lines."""
    findings: list[CodeQualityFinding] = []
    counters: Counter[str] = Counter()
    files = context.get("changed_files", [])
    static_files = {
        item.get("path"): item
        for item in context.get("static_analysis", {}).get("files", [])
        if item.get("path")
    }

    for file in files:
        path = file.get("filename")
        content = file.get("content")
        if (
            not path
            or file.get("status") == "removed"
            or not isinstance(content, str)
        ):
            continue

        added_lines = extract_added_lines(file.get("patch"))
        for line, text in added_lines.items():
            if not _PLACEHOLDER_PATTERN.search(text):
                continue
            findings.append(_finding(
                title="Unresolved implementation placeholder",
                category=CodeQualityCategory.PLACEHOLDER,
                severity=CodeQualitySeverity.LOW,
                file_path=path,
                line=line,
                evidence=text,
                explanation=(
                    "The added line contains an explicit TODO, FIXME, XXX, "
                    "or unimplemented marker."
                ),
                recommendation=(
                    "Complete the implementation or track the remaining work "
                    "outside the production code path."
                ),
                rule_id="source.placeholder_marker",
            ))
            counters["placeholders"] += 1

        repository_evidence = static_files.get(path, {})
        for diagnostic in repository_evidence.get("syntax_diagnostics", []):
            line = diagnostic.get("line")
            source_line = added_lines.get(line)
            if source_line is None:
                continue
            findings.append(_finding(
                title="Syntax error in changed source",
                category=CodeQualityCategory.CORRECTNESS,
                severity=CodeQualitySeverity.HIGH,
                file_path=path,
                line=line,
                evidence=source_line,
                explanation=(
                    diagnostic.get("message")
                    or "The repository parser reported a syntax error here."
                ),
                recommendation="Correct the syntax error before merging.",
                rule_id="repository.syntax_error",
            ))
            counters["syntax_errors"] += 1

        for dependency in repository_evidence.get("dependencies", []):
            line = dependency.get("line")
            source_line = added_lines.get(line)
            if (
                dependency.get("status") != "unresolved"
                or source_line is None
            ):
                continue
            source = dependency.get("source") or "import"
            findings.append(_finding(
                title=f"Unresolved internal import: {source}",
                category=CodeQualityCategory.CORRECTNESS,
                severity=CodeQualitySeverity.HIGH,
                file_path=path,
                line=line,
                evidence=source_line,
                explanation=(
                    "The commit-consistent repository dependency graph could "
                    "not resolve this import to a repository file or external "
                    "dependency."
                ),
                recommendation=(
                    "Verify the import path and package/module structure, "
                    "or declare the dependency."
                ),
                rule_id="repository.unresolved_import",
            ))
            counters["unresolved_imports"] += 1

        if path.lower().endswith(".py"):
            python_findings = _python_findings(
                path=path,
                content=content,
                added_lines=added_lines,
            )
            findings.extend(python_findings)
            counters["unused_imports"] += sum(
                item.rule_id == "python.unused_import"
                for item in python_findings
            )
            counters["complex_functions"] += sum(
                item.rule_id == "python.high_complexity"
                for item in python_findings
            )

    unique_findings: list[CodeQualityFinding] = []
    seen: set[tuple[str, int, str]] = set()
    for finding in findings:
        key = (
            finding.file_path,
            finding.line,
            finding.rule_id or finding.title,
        )
        if key in seen:
            continue
        seen.add(key)
        unique_findings.append(finding)

    metrics = {
        "checked_files": sum(
            1 for file in files
            if file.get("status") != "removed"
            and isinstance(file.get("content"), str)
        ),
        "python_files": sum(
            1 for file in files
            if file.get("status") != "removed"
            and isinstance(file.get("content"), str)
            and file.get("filename", "").lower().endswith(".py")
        ),
        "findings": len(unique_findings),
        "syntax_errors": counters["syntax_errors"],
        "unresolved_imports": counters["unresolved_imports"],
        "unused_imports": counters["unused_imports"],
        "complex_functions": counters["complex_functions"],
        "placeholders": counters["placeholders"],
    }
    return StaticQualityAnalysis(
        findings=unique_findings,
        metrics=metrics,
        source_commit_sha=context.get("pull_request", {}).get("head_sha"),
    )
