from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker

from app.integrations.github.client import GitHubAPIError
from app.modules.repositories.cache import (
    InMemoryRepositoryArtifactCache,
    SqlAlchemyRepositoryArtifactCache,
)
from app.modules.repositories.dependency_graph import build_dependency_graph
from app.modules.repositories.dependency_resolver import (
    resolve_python_import_path,
    resolve_import_path,
)
from app.modules.repositories.indexer import (
    build_repository_index,
    index_source_file,
)
from app.modules.repositories.service import (
    IncrementalIndexUnsafe,
    build_incremental_repository_index,
    build_repository_intelligence,
)
from app.modules.repositories.snapshot_builder import build_repository_snapshot


def _snapshot(commit, files):
    return {
        "schema_version": "1.1",
        "repository": {
            "owner": "Example",
            "name": "Project",
            "full_name": "Example/Project",
            "identity": "example/project",
        },
        "commit": {
            "sha": commit,
            "parent_sha": None,
            "root_tree_sha": f"tree-{commit}",
        },
        "summary": {},
        "directories": [],
        "files": [
            {
                "path": path,
                "sha": sha,
                "size": len(path),
                "mode": "100644",
                "extension": "." + path.rsplit(".", 1)[-1],
                "is_symlink": False,
            }
            for path, sha in files.items()
        ],
        "submodules": [],
    }


class FakeGitHub:
    def __init__(self):
        self.commit_data = {}
        self.trees = {}
        self.contents = {}
        self.comparisons = {}
        self.content_requests = []

    async def get_repository_commit(self, owner, repo, ref):
        return self.commit_data[ref]

    async def get_repository_tree(self, owner, repo, ref, commit_data=None):
        commit = commit_data or self.commit_data[ref]
        sha = commit["sha"]
        return {
            "commit_sha": sha,
            "parent_sha": (
                commit["parents"][0]["sha"]
                if commit.get("parents")
                else None
            ),
            "root_tree_sha": commit["tree"]["sha"],
            "tree": self.trees[sha],
            "truncated": False,
        }

    async def get_file_content(self, owner, repo, path, ref):
        self.content_requests.append((ref, path))
        try:
            return self.contents[(ref, path)]
        except KeyError as exc:
            raise GitHubAPIError(f"Missing fixture {ref}:{path}") from exc

    async def compare_commits(self, owner, repo, base, head):
        return self.comparisons[(base, head)]


def _blob(path, sha):
    return {
        "path": path,
        "sha": sha,
        "size": 20,
        "mode": "100644",
        "type": "blob",
    }


def _fixture_client():
    github = FakeGitHub()
    github.commit_data = {
        "base": {
            "sha": "base",
            "tree": {"sha": "tree-base"},
            "parents": [],
        },
        "head": {
            "sha": "head",
            "tree": {"sha": "tree-head"},
            "parents": [{"sha": "base"}],
        },
    }
    github.trees = {
        "base": [
            _blob("src/app.ts", "app-1"),
            _blob("src/lib.ts", "lib-1"),
            _blob("src/dead.ts", "dead-1"),
        ],
        "head": [
            _blob("src/app.ts", "app-2"),
            _blob("src/core.ts", "lib-1"),
            _blob("src/new.ts", "new-1"),
        ],
    }
    github.contents = {
        ("base", "src/app.ts"): 'import { lib } from "./lib";\nexport const app = lib;\n',
        ("base", "src/lib.ts"): "export const lib = 1;\n",
        ("base", "src/dead.ts"): "export const dead = 1;\n",
        ("head", "src/app.ts"): 'import { lib } from "./core";\nexport const app = lib;\n',
        ("head", "src/core.ts"): "export const lib = 1;\n",
        ("head", "src/new.ts"): "export const fresh = 2;\n",
    }
    github.comparisons[("base", "head")] = [
        {"filename": "src/app.ts", "status": "modified"},
        {
            "filename": "src/core.ts",
            "previous_filename": "src/lib.ts",
            "status": "renamed",
        },
        {"filename": "src/new.ts", "status": "added"},
        {"filename": "src/dead.ts", "status": "removed"},
    ]
    return github


@pytest.mark.asyncio
async def test_cache_hit_and_commit_invalidation():
    github = _fixture_client()
    cache = InMemoryRepositoryArtifactCache()

    first = await build_repository_intelligence(
        github, "Example", "Project", "base", cache=cache
    )
    initial_reads = len(github.content_requests)
    repeat = await build_repository_intelligence(
        github, "example", "project", "base", cache=cache
    )

    assert first.strategy == "full"
    assert repeat.strategy == "cache_hit"
    assert repeat.source_commit_sha == "base"
    assert len(github.content_requests) == initial_reads

    second = await build_repository_intelligence(
        github, "Example", "Project", "head", cache=cache
    )
    assert second.source_commit_sha == "head"
    assert second.strategy == "incremental"
    assert all(
        artifact["commit"]["sha"] == "head"
        for artifact in (
            second.snapshot,
            second.index,
            second.graph,
        )
    )


@pytest.mark.asyncio
async def test_incremental_index_matches_full_rebuild_with_changes():
    github = _fixture_client()
    cache = InMemoryRepositoryArtifactCache()
    previous_snapshot = await build_repository_snapshot(
        github, "Example", "Project", "base",
        commit_data=github.commit_data["base"],
    )
    previous_index = await build_repository_index(github, previous_snapshot)
    previous_graph = build_dependency_graph(
        previous_index, {}, previous_snapshot
    )
    cache.put(
        "example/project",
        previous_snapshot,
        previous_index,
        previous_graph,
    )
    before_reads = len(github.content_requests)

    result = await build_repository_intelligence(
        github, "Example", "Project", "head", cache=cache
    )
    incremental_reads = github.content_requests[before_reads:]

    full_index = await build_repository_index(github, result.snapshot)
    full_graph = build_dependency_graph(
        full_index, {}, result.snapshot
    )

    assert result.change_summary == {
        "added": ["src/new.ts"],
        "modified": ["src/app.ts"],
        "deleted": ["src/dead.ts"],
        "renamed": ["src/lib.ts -> src/core.ts"],
    }
    assert incremental_reads == [
        ("head", "src/app.ts"),
        ("head", "src/new.ts"),
    ]
    assert result.index == full_index
    assert result.graph == full_graph


@pytest.mark.asyncio
async def test_incomplete_github_comparison_falls_back_to_full_index():
    github = _fixture_client()
    cache = InMemoryRepositoryArtifactCache()
    previous_snapshot = await build_repository_snapshot(
        github, "Example", "Project", "base",
        commit_data=github.commit_data["base"],
    )
    previous_index = await build_repository_index(github, previous_snapshot)
    previous_graph = build_dependency_graph(
        previous_index, {}, previous_snapshot
    )
    cache.put(
        "example/project",
        previous_snapshot,
        previous_index,
        previous_graph,
    )
    github.comparisons[("base", "head")] = []

    result = await build_repository_intelligence(
        github, "Example", "Project", "head", cache=cache
    )

    assert result.strategy == "full"
    assert len(result.index["files"]) == 3


@pytest.mark.asyncio
async def test_incremental_index_requires_direct_parent():
    github = _fixture_client()
    previous_snapshot = _snapshot("old", {"src/a.ts": "a"})
    previous_index = {
        "schema_version": "1.3",
        "repository": previous_snapshot["repository"],
        "commit": {"sha": "old"},
        "files": [],
    }
    current_snapshot = _snapshot("new", {"src/a.ts": "a"})
    current_snapshot["commit"]["parent_sha"] = "different"

    with pytest.raises(IncrementalIndexUnsafe):
        await build_incremental_repository_index(
            github,
            previous_snapshot,
            previous_index,
            current_snapshot,
        )


def test_python_index_records_common_imports_and_declarations():
    index = index_source_file(
        "src/pkg/consumer.py",
        "consumer-sha",
        (
            "import pkg.module as mod\n"
            "from . import sibling\n"
            "from ..shared import helper as run\n"
            "import requests\n"
            "\n"
            "def execute():\n"
            "    return mod.value\n"
        ),
    )

    assert index["language"] == "python"
    assert [item["source"] for item in index["imports"]] == [
        "pkg.module",
        "",
        "shared",
        "requests",
    ]
    assert index["imports"][2]["relative_level"] == 2
    assert index["declarations"][0]["name"] == "execute"


def test_python_dependency_resolution_for_absolute_relative_and_external():
    known_files = {
        "src/pkg/__init__.py",
        "src/pkg/module.py",
        "src/pkg/sub/__init__.py",
        "src/pkg/sub/consumer.py",
        "src/pkg/sub/sibling.py",
        "src/shared.py",
        "src/pkg/shared.py",
    }
    absolute = resolve_python_import_path(
        "src/pkg/sub/consumer.py",
        "pkg.module",
        known_files,
    )
    relative = resolve_python_import_path(
        "src/pkg/sub/consumer.py",
        "",
        known_files,
        relative_level=1,
        imported_symbols=[{"imported": "sibling"}],
    )
    parent_relative = resolve_python_import_path(
        "src/pkg/sub/consumer.py",
        "shared",
        known_files,
        relative_level=2,
    )
    external = resolve_python_import_path(
        "src/pkg/sub/consumer.py",
        "requests",
        known_files,
    )

    assert absolute["resolved_path"] == "src/pkg/module.py"
    assert relative["resolved_path"] == "src/pkg/sub/sibling.py"
    assert parent_relative["resolved_path"] == "src/pkg/shared.py"
    assert external["status"] == "external"


def test_typescript_alias_and_relative_import_resolution():
    known_files = {
        "src/pages/review.ts",
        "src/modules/repositories/indexer.ts",
        "src/lib/constants.ts",
    }
    alias = resolve_import_path(
        "src/pages/review.ts",
        "@/modules/repositories/indexer",
        known_files,
        paths={"@/*": ["./src/*"]},
    )
    relative = resolve_import_path(
        "src/pages/review.ts",
        "../lib/constants",
        known_files,
    )

    assert alias["status"] == "resolved"
    assert alias["resolved_path"] == "src/modules/repositories/indexer.ts"
    assert relative["status"] == "resolved"
    assert relative["resolved_path"] == "src/lib/constants.ts"


def test_python_graph_records_resolved_and_unresolved_imports():
    snapshot = _snapshot(
        "python-commit",
        {
            "pkg/__init__.py": "pkg-init",
            "pkg/service.py": "service",
            "pkg/helpers.py": "helpers",
            "pkg/child.py": "child",
        },
    )
    index = {
        "schema_version": "1.3",
        "repository": snapshot["repository"],
        "commit": {"sha": "python-commit"},
        "files": [
            index_source_file(
                "pkg/service.py",
                "service",
                (
                    "from .helpers import run\n"
                    "from .missing_local_module import run\n"
                    "from pkg import child\n"
                    "from . import child\n"
                ),
            ),
            index_source_file(
                "pkg/helpers.py",
                "helpers",
                "def run():\n    return True\n",
            ),
            index_source_file(
                "pkg/__init__.py",
                "pkg-init",
                "from .service import run\n",
            ),
            index_source_file(
                "pkg/child.py",
                "child",
                "value = 1\n",
            ),
        ],
    }

    graph = build_dependency_graph(index, {}, snapshot)
    dependencies = graph["nodes"]["pkg/service.py"]["dependencies"]

    assert dependencies[0]["status"] == "resolved"
    assert dependencies[0]["resolved_path"] == "pkg/helpers.py"
    assert dependencies[1]["status"] == "unresolved"
    assert {
        item["resolved_path"]
        for item in dependencies
        if item["resolution_kind"] == "python_submodule"
    } == {"pkg/child.py"}
    assert any(
        item["line"] == 4
        and item["resolved_path"] == "pkg/child.py"
        for item in dependencies
    )


@pytest.mark.asyncio
async def test_cache_schema_migration_and_persistence(tmp_path, monkeypatch):
    database_path = tmp_path / "intelligence.sqlite"
    monkeypatch.setenv(
        "REPOSITORY_INTELLIGENCE_DATABASE_URL",
        f"sqlite:///{database_path.as_posix()}",
    )
    backend_dir = Path(__file__).resolve().parents[1]
    config = Config(str(backend_dir / "alembic.ini"))
    config.set_main_option(
        "script_location",
        str(backend_dir / "alembic"),
    )
    command.upgrade(config, "head")
    command.upgrade(config, "head")

    engine = create_engine(f"sqlite:///{database_path.as_posix()}")
    session_factory = sessionmaker(engine)
    cache = SqlAlchemyRepositoryArtifactCache(session_factory)
    snapshot = _snapshot("persisted", {"src/a.py": "file-sha"})
    index = {
        "schema_version": "1.3",
        "repository": snapshot["repository"],
        "commit": {"sha": "persisted"},
        "files": [],
    }
    graph = {
        "schema_version": "1.2",
        "repository": snapshot["repository"],
        "commit": {"sha": "persisted"},
        "nodes": {},
    }

    cache.put("example/project", snapshot, index, graph)
    cache.put("example/project", snapshot, index, graph)
    loaded = cache.get("example/project", "persisted")

    assert loaded is not None
    assert loaded["snapshot"]["commit"]["sha"] == "persisted"
    assert set(inspect(engine).get_table_names()) >= {
        "repositories",
        "repository_commits",
        "repository_artifacts",
    }

    cache.invalidate("example/project", "persisted")
    assert cache.get("example/project", "persisted") is None

    engine.dispose()
