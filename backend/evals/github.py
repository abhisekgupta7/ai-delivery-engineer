"""A stand-in for GitHubClient that serves one labelled pull request."""

import difflib
import hashlib
from typing import Any

from app.integrations.github.client import GitHubAPIError
from evals.dataset import Case

OWNER = "acme"
HEAD_BRANCH = "feature"
PULL_NUMBER = 1


def _sha(*parts: str) -> str:
    return hashlib.sha1("\0".join(parts).encode()).hexdigest()


def _tree_sha(files: dict[str, str]) -> str:
    return _sha(*(part for item in sorted(files.items()) for part in item))


def file_patch(before: str, after: str) -> str:
    """Return hunks only, as GitHub does for each changed file."""
    lines = list(difflib.unified_diff(
        before.splitlines(),
        after.splitlines(),
        lineterm="",
    ))
    return "\n".join(lines[2:])


class CaseGitHub:
    def __init__(self, case: Case) -> None:
        self.case = case
        self.base_sha = _tree_sha(case.base)
        self.head_sha = _tree_sha(case.head)
        self._trees = {self.base_sha: case.base, self.head_sha: case.head}

    def _files(self, ref: str) -> dict[str, str]:
        return self._trees[self.head_sha if ref == HEAD_BRANCH else ref]

    async def get_pull_request(self, owner, repo, pull_number):
        files = await self.get_pull_request_files(owner, repo, pull_number)
        return {
            "number": pull_number,
            "title": self.case.title,
            "body": self.case.description,
            "state": "open",
            "user": {"login": "contributor"},
            "base": {
                "ref": "main",
                "sha": self.base_sha,
                # Unique per case, so cached artifacts never cross cases.
                "repo": {"id": int(self.head_sha[:12], 16)},
            },
            "head": {"ref": HEAD_BRANCH, "sha": self.head_sha},
            "html_url": f"https://github.com/{owner}/{repo}/pull/1",
            "additions": sum(file["additions"] for file in files),
            "deletions": sum(file["deletions"] for file in files),
            "changed_files": len(files),
        }

    async def get_pull_request_files(self, owner, repo, pull_number):
        del owner, repo, pull_number
        result = []
        for path, after in self.case.changed.items():
            before = self.case.base.get(path)
            patch = file_patch(before or "", after)
            lines = patch.splitlines()
            additions = sum(line.startswith("+") for line in lines)
            deletions = sum(line.startswith("-") for line in lines)
            result.append({
                "filename": path,
                "status": "added" if before is None else "modified",
                "additions": additions,
                "deletions": deletions,
                "changes": additions + deletions,
                "patch": patch,
            })
        return result

    async def get_pull_request_diff(self, owner, repo, pull_number):
        files = await self.get_pull_request_files(owner, repo, pull_number)
        return "\n".join(
            f"--- a/{file['filename']}\n+++ b/{file['filename']}\n"
            f"{file['patch']}"
            for file in files
        )

    async def get_file_content(self, owner, repo, path, ref):
        del owner, repo
        try:
            return self._files(ref)[path]
        except KeyError:
            raise GitHubAPIError(
                "GitHub API returned HTTP 404.",
                status_code=404,
            ) from None

    async def get_file_content_with_sha(
        self,
        owner,
        repo,
        path,
        ref,
        *,
        max_bytes,
    ):
        del max_bytes
        content = await self.get_file_content(owner, repo, path, ref)
        return content, _sha(content)

    async def get_repository_branch(self, owner, repo, branch):
        del owner, repo
        return {
            "name": branch,
            "commit_sha": self.head_sha,
            "protected": False,
        }

    async def get_repository_commit(self, owner, repo, ref):
        del owner, repo
        sha = self.head_sha if ref == HEAD_BRANCH else ref
        parents = [] if sha == self.base_sha else [{"sha": self.base_sha}]
        return {"sha": sha, "tree": {"sha": sha}, "parents": parents}

    async def get_repository_tree(self, owner, repo, ref, commit_data=None):
        commit: dict[str, Any] = (
            commit_data or await self.get_repository_commit(owner, repo, ref)
        )
        parents = commit["parents"]
        return {
            "commit_sha": commit["sha"],
            "parent_sha": parents[0]["sha"] if parents else None,
            "root_tree_sha": commit["tree"]["sha"],
            "tree": [
                {
                    "path": path,
                    "sha": _sha(content),
                    "size": len(content.encode()),
                    "mode": "100644",
                    "type": "blob",
                }
                for path, content in self._files(commit["sha"]).items()
            ],
            "truncated": False,
        }
