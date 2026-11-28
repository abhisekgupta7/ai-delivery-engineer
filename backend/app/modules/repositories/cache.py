from typing import Any, Protocol

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import (
    RepositoryArtifactRecord,
    RepositoryCommitRecord,
    RepositoryRecord,
)

ARTIFACT_KINDS = ("snapshot", "index", "graph")


class RepositoryArtifactCache(Protocol):
    def get(
        self,
        repository_identity: str,
        commit_sha: str,
    ) -> dict[str, Any] | None: ...

    def put(
        self,
        repository_identity: str,
        snapshot: dict[str, Any],
        index: dict[str, Any],
        graph: dict[str, Any],
    ) -> None: ...

    def invalidate(self, repository_identity: str, commit_sha: str) -> None: ...


class InMemoryRepositoryArtifactCache:
    def __init__(self) -> None:
        self._artifacts: dict[tuple[str, str], dict[str, Any]] = {}

    def get(
        self,
        repository_identity: str,
        commit_sha: str,
    ) -> dict[str, Any] | None:
        artifacts = self._artifacts.get((repository_identity, commit_sha))
        return dict(artifacts) if artifacts is not None else None

    def put(
        self,
        repository_identity: str,
        snapshot: dict[str, Any],
        index: dict[str, Any],
        graph: dict[str, Any],
    ) -> None:
        commit_sha = snapshot["commit"]["sha"]
        self._artifacts[(repository_identity, commit_sha)] = {
            "snapshot": snapshot,
            "index": index,
            "graph": graph,
        }

    def invalidate(self, repository_identity: str, commit_sha: str) -> None:
        self._artifacts.pop((repository_identity, commit_sha), None)


class SqlAlchemyRepositoryArtifactCache:
    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self._sessions = sessions

    def get(
        self,
        repository_identity: str,
        commit_sha: str,
    ) -> dict[str, Any] | None:
        with self._sessions() as session:
            rows = session.scalars(
                select(RepositoryArtifactRecord).where(
                    RepositoryArtifactRecord.repository_identity
                    == repository_identity,
                    RepositoryArtifactRecord.commit_sha == commit_sha,
                )
            ).all()
            payloads = {row.artifact_kind: row.payload for row in rows}

        if not all(kind in payloads for kind in ARTIFACT_KINDS):
            return None

        return payloads

    def put(
        self,
        repository_identity: str,
        snapshot: dict[str, Any],
        index: dict[str, Any],
        graph: dict[str, Any],
    ) -> None:
        repository = snapshot["repository"]
        commit = snapshot["commit"]
        commit_sha = commit["sha"]

        with self._sessions.begin() as session:
            repository_record = session.get(
                RepositoryRecord,
                repository_identity,
            )
            if repository_record is None:
                session.add(RepositoryRecord(
                    identity=repository_identity,
                    owner=repository["owner"],
                    name=repository["name"],
                ))
                session.flush()
            else:
                repository_record.owner = repository["owner"]
                repository_record.name = repository["name"]

            commit_record = session.get(
                RepositoryCommitRecord,
                (repository_identity, commit_sha),
            )
            if commit_record is None:
                session.add(RepositoryCommitRecord(
                    repository_identity=repository_identity,
                    commit_sha=commit_sha,
                    parent_sha=commit.get("parent_sha"),
                    root_tree_sha=commit.get("root_tree_sha"),
                ))
            else:
                commit_record.parent_sha = commit.get("parent_sha")
                commit_record.root_tree_sha = commit.get("root_tree_sha")

            for kind, payload in (
                ("snapshot", snapshot),
                ("index", index),
                ("graph", graph),
            ):
                artifact = session.get(
                    RepositoryArtifactRecord,
                    (repository_identity, commit_sha, kind),
                )
                if artifact is None:
                    session.add(RepositoryArtifactRecord(
                        repository_identity=repository_identity,
                        commit_sha=commit_sha,
                        artifact_kind=kind,
                        payload=payload,
                    ))
                else:
                    artifact.payload = payload

    def invalidate(self, repository_identity: str, commit_sha: str) -> None:
        with self._sessions.begin() as session:
            session.execute(
                delete(RepositoryArtifactRecord).where(
                    RepositoryArtifactRecord.repository_identity
                    == repository_identity,
                    RepositoryArtifactRecord.commit_sha == commit_sha,
                )
            )
            session.execute(
                delete(RepositoryCommitRecord).where(
                    RepositoryCommitRecord.repository_identity
                    == repository_identity,
                    RepositoryCommitRecord.commit_sha == commit_sha,
                )
            )


def create_postgres_cache(database_url: str) -> SqlAlchemyRepositoryArtifactCache:
    from sqlalchemy import create_engine

    engine = create_engine(database_url, pool_pre_ping=True)
    return SqlAlchemyRepositoryArtifactCache(sessionmaker(engine))
