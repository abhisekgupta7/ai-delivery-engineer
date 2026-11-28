
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

# Ensure imports work when executed with:
# python -m scripts.test_dependency_graph
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.modules.repositories.dependency_graph import (
    build_dependency_graph,
    get_transitive_dependents,
)


TS_CONFIG = {
    "compilerOptions": {
        "paths": {
            "@/*": ["./src/*"],
        }
    }
}


def create_repository_index() -> dict[str, Any]:
    """
    Test repository:

        src/
          main.ts       -> imports utils.ts
          utils.ts      -> imports constants.ts
          constants.ts
          components/
            button.tsx  -> imports utils.ts
    """

    return {
        "schema_version": "1.2",
        "repository": {
            "full_name": "test-owner/test-repository",
        },
        "metadata": {
            "commit_sha": "test-commit-123",
        },
        "commit_sha": "test-commit-123",
        "files": [
            {
                "path": "src/main.ts",
                "sha": "sha-main",
                "imports": [
                    {
                        "source": "./utils",
                        "kind": "relative",
                        "line": 1,
                    }
                ],
            },
            {
                "path": "src/utils.ts",
                "sha": "sha-utils",
                "imports": [
                    {
                        "source": "./constants",
                        "kind": "relative",
                        "line": 1,
                    }
                ],
            },
            {
                "path": "src/constants.ts",
                "sha": "sha-constants",
                "imports": [],
            },
            {
                "path": "src/components/button.tsx",
                "sha": "sha-button",
                "imports": [
                    {
                        "source": "../utils",
                        "kind": "relative",
                        "line": 1,
                    }
                ],
            },
        ],
    }


def build_test_graph() -> dict[str, Any]:
    return build_dependency_graph(
        repository_index=create_repository_index(),
        tsconfig=TS_CONFIG,
    )


def assert_true(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def test_graph_construction() -> None:
    graph = build_test_graph()

    assert_true("nodes" in graph, "Graph must contain nodes")
    assert_true("edges" in graph, "Graph must contain edges")
    assert_true("summary" in graph, "Graph must contain summary")

    nodes = graph["nodes"]

    expected_files = {
        "src/main.ts",
        "src/utils.ts",
        "src/constants.ts",
        "src/components/button.tsx",
    }

    assert_true(
        expected_files.issubset(set(nodes.keys())),
        "Graph is missing expected source files",
    )

    assert_true(
        graph["summary"]["total_files"] == 4,
        "Expected four files in the graph",
    )

    print("PASS: graph construction")


def test_forward_dependency_resolution() -> None:
    graph = build_test_graph()
    nodes = graph["nodes"]

    main_dependencies = nodes["src/main.ts"]["dependencies"]

    resolved_paths = {
        dependency.get("resolved_path")
        for dependency in main_dependencies
        if dependency.get("status") == "resolved"
    }

    assert_true(
        "src/utils.ts" in resolved_paths,
        "main.ts should depend on utils.ts",
    )

    utils_dependencies = nodes["src/utils.ts"]["dependencies"]

    resolved_paths = {
        dependency.get("resolved_path")
        for dependency in utils_dependencies
        if dependency.get("status") == "resolved"
    }

    assert_true(
        "src/constants.ts" in resolved_paths,
        "utils.ts should depend on constants.ts",
    )

    print("PASS: forward dependency resolution")


def test_reverse_dependency_construction() -> None:
    graph = build_test_graph()

    reverse_dependencies = graph["reverse_dependencies"]

    utils_dependents = reverse_dependencies["src/utils.ts"]

    assert_true(
        "src/main.ts" in utils_dependents,
        "main.ts should be a reverse dependency of utils.ts",
    )

    assert_true(
        "src/components/button.tsx" in utils_dependents,
        "button.tsx should be a reverse dependency of utils.ts",
    )

    constants_dependents = reverse_dependencies["src/constants.ts"]

    assert_true(
        "src/utils.ts" in constants_dependents,
        "utils.ts should be a reverse dependency of constants.ts",
    )

    print("PASS: reverse dependency construction")

def test_transitive_dependent_traversal() -> None:
    graph = build_test_graph()

    dependents = get_transitive_dependents(
        graph,
        ["src/constants.ts"],
    )

    dependent_paths = {
        item if isinstance(item, str) else item["path"]
        for item in dependents
    }

    expected_dependents = {
        "src/utils.ts",
        "src/main.ts",
        "src/components/button.tsx",
    }

    assert_true(
        expected_dependents.issubset(dependent_paths),
        f"Expected {expected_dependents}, got {dependent_paths}",
    )

    print("PASS: transitive dependent traversal")


def test_maximum_traversal_depth() -> None:
    graph = build_test_graph()

    dependents = get_transitive_dependents(
        graph,
        ["src/constants.ts"],
        max_depth=1,
    )

    dependent_paths = {
        item if isinstance(item, str) else item["path"]
        for item in dependents
    }

    # At depth 1, only direct dependents should be included.
    expected = {"src/utils.ts"}

    assert_true(
        dependent_paths == expected,
        f"Expected depth-1 dependents {expected}, got {dependent_paths}",
    )

    print("PASS: maximum traversal depth")


def main() -> None:
    print("=" * 60)
    print("AI DELIVERY ENGINEER - DEPENDENCY GRAPH TESTS")
    print("=" * 60)

    tests = [
        test_graph_construction,
        test_forward_dependency_resolution,
        test_reverse_dependency_construction,
        test_transitive_dependent_traversal,
        test_maximum_traversal_depth,
    ]

    for test in tests:
        test()

    print()
    print("ALL DEPENDENCY GRAPH TESTS PASSED")


if __name__ == "__main__":
    main()
