
import json
from collections import Counter
from pathlib import Path

from app.modules.repositories.dependency_graph import (
    build_dependency_graph,
    get_transitive_dependents,
)


BACKEND_DIR = Path(__file__).resolve().parents[1]

INDEX_PATH = (
    BACKEND_DIR
    / "repository_abhisekgupta7_everything_index.json"
)

SNAPSHOT_PATH = (
    BACKEND_DIR
    / "repository_abhisekgupta7_everything_snapshot.json"
)

OUTPUT_PATH = (
    BACKEND_DIR
    / "repository_abhisekgupta7_everything_dependency_graph.json"
)

TSCONFIG = {
    "compilerOptions": {
        "paths": {
            "@/*": ["./src/*"]
        }
    }
}


def load_json(path: Path) -> dict:
    if not path.is_file():
        raise FileNotFoundError(f"File not found: {path}")

    with path.open("r", encoding="utf-8") as file:
        return json.load(file)


def get_commit_sha(metadata: dict) -> str | None:
    commit = metadata.get("commit")

    if isinstance(commit, dict):
        return commit.get("sha")

    if isinstance(commit, str):
        return commit

    return None


def main():
    print("=" * 65)
    print("AI DELIVERY ENGINEER - REPOSITORY DEPENDENCY GRAPH")
    print("=" * 65)

    print("\n[1/4] Loading repository index and snapshot...")

    repository_index = load_json(INDEX_PATH)
    repository_snapshot = load_json(SNAPSHOT_PATH)

    index_commit = get_commit_sha(repository_index)
    snapshot_commit = get_commit_sha(repository_snapshot)

    if not index_commit or not snapshot_commit:
        raise ValueError(
            "Repository index or snapshot is missing its commit SHA."
        )

    if index_commit != snapshot_commit:
        raise RuntimeError(
            "Commit mismatch. Refusing to build an inconsistent graph.\n"
            f"Index:    {index_commit}\n"
            f"Snapshot: {snapshot_commit}"
        )

    index_repository = repository_index.get("repository", {})
    snapshot_repository = repository_snapshot.get("repository", {})

    if (
        index_repository.get("full_name")
        != snapshot_repository.get("full_name")
    ):
        raise RuntimeError(
            "Repository mismatch between index and snapshot."
        )

    print(f"Repository:       {index_repository.get('full_name')}")
    print(f"Commit:           {index_commit}")
    print(f"Indexed files:    {len(repository_index.get('files', []))}")
    print(f"Snapshot files:   {len(repository_snapshot.get('files', []))}")

    print("\n[2/4] Building complete dependency graph...")

    graph = build_dependency_graph(
        repository_index=repository_index,
        repository_snapshot=repository_snapshot,
        tsconfig=TSCONFIG,
    )

    if get_commit_sha(graph) != index_commit:
        raise RuntimeError(
            "Generated graph commit does not match input commit."
        )

    print("\n[3/4] Saving dependency graph...")

    with OUTPUT_PATH.open("w", encoding="utf-8") as file:
        json.dump(
            graph,
            file,
            indent=2,
            ensure_ascii=False,
        )

    summary = graph["summary"]

    print("\n" + "=" * 65)
    print("DEPENDENCY GRAPH SUMMARY")
    print("=" * 65)

    for key, value in summary.items():
        print(f"{key.replace('_', ' ').title():30} {value}")

    total = summary["total_imports"]

    if total:
        print("\nRESOLUTION RATES")

        for key in (
            "resolved_imports",
            "external_imports",
            "unresolved_imports",
        ):
            count = summary[key]
            percentage = (count / total) * 100
            print(f"{key:25} {count:4} ({percentage:.1f}%)")

    unresolved = []

    for path, node in graph["nodes"].items():
        for dependency in node["dependencies"]:
            if dependency["status"] == "unresolved":
                unresolved.append({
                    "file": path,
                    "source": dependency["source"],
                    "line": dependency["line"],
                    "kind": dependency["resolution_kind"],
                })

    print("\n" + "=" * 65)
    print("UNRESOLVED IMPORTS")
    print("=" * 65)

    if unresolved:
        for item in unresolved:
            print(
                f"{item['file']}:{item['line']} "
                f"-> {item['source']} "
                f"[{item['kind']}]"
            )
    else:
        print("No unresolved imports.")

    dependents = Counter({
        path: len(files)
        for path, files in graph["reverse_dependencies"].items()
    })

    print("\n" + "=" * 65)
    print("TOP 10 FILES BY DIRECT DEPENDENT COUNT")
    print("=" * 65)

    for path, count in dependents.most_common(10):
        print(f"{count:3} dependents | {path}")

    print("\n" + "=" * 65)
    print("SAMPLE TRANSITIVE IMPACT ANALYSIS")
    print("=" * 65)

    sample_paths = [
        "src/lib/db/index.ts",
        "src/lib/db/schema.ts",
        "src/lib/payments.ts",
    ]

    for changed_path in sample_paths:
        if changed_path not in graph["nodes"]:
            continue

        results = get_transitive_dependents(
            graph,
            [changed_path],
            max_depth=5,
        )

        print(f"\nChanged file: {changed_path}")
        print(f"Potential dependents: {len(results)}")

        for item in results[:15]:
            print(f"  Depth {item['depth']}: {item['path']}")

        if len(results) > 15:
            print(f"  ... and {len(results) - 15} more")

    print("\n" + "=" * 65)
    print("ASSET RESOLUTION CHECK")
    print("=" * 65)

    css_path = "src/app/globals.css"

    if css_path in graph["nodes"]:
        print(f"CSS node found: {css_path}")
        print(f"Category: {graph['nodes'][css_path]['file_category']}")
    else:
        print(f"WARNING: CSS node missing: {css_path}")

    layout_node = graph["nodes"].get("src/app/layout.tsx", {})

    css_dependency = next(
        (
            dependency
            for dependency in layout_node.get("dependencies", [])
            if dependency["source"] == "./globals.css"
        ),
        None,
    )

    if css_dependency:
        print(f"CSS import status: {css_dependency['status']}")
        print(f"Resolved path: {css_dependency['resolved_path']}")
        print(f"Target type: {css_dependency['resolved_target_type']}")
    else:
        print("WARNING: CSS import not found in layout.tsx")

    print("\n" + "=" * 65)
    print("SUCCESS: DEPENDENCY GRAPH GENERATED")
    print(f"Output: {OUTPUT_PATH.name}")
    print("=" * 65)


if __name__ == "__main__":
    main()
