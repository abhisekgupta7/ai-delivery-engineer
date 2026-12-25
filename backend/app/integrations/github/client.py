
import asyncio
import base64
import re
import time
from collections.abc import Awaitable, Callable, Iterable
from typing import Any, TypeVar
from urllib.parse import quote

import httpx

from app.core.metrics import increment, observe

GITHUB_API_URL = "https://api.github.com"
GITHUB_API_VERSION = "2022-11-28"


class GitHubAPIError(Exception):
    """Raised when the GitHub API returns an unsuccessful response."""

    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


Item = TypeVar("Item")
Result = TypeVar("Result")

_MAX_CONCURRENT_FETCHES = 8


async def gather_bounded(
    operation: Callable[[Item], Awaitable[Result]],
    items: Iterable[Item],
) -> list[Result]:
    """Run operation for every item, in order, without flooding GitHub."""
    semaphore = asyncio.Semaphore(_MAX_CONCURRENT_FETCHES)

    async def run(item: Item) -> Result:
        async with semaphore:
            return await operation(item)

    tasks = [asyncio.ensure_future(run(item)) for item in items]
    try:
        return await asyncio.gather(*tasks)
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise


class GitHubClient:
    def __init__(self, access_token: str):
        self._client = httpx.AsyncClient(
            base_url=GITHUB_API_URL,
            headers={
                "Authorization": f"Bearer {access_token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": GITHUB_API_VERSION,
            },
            timeout=30.0,
        )

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_value, traceback):
        await self.close()

    async def close(self):
        await self._client.aclose()

    async def _request(
        self,
        method: str,
        path: str,
        **kwargs: Any,
    ) -> httpx.Response:
        started = time.perf_counter()
        for attempt in range(3):
            try:
                response = await self._client.request(
                    method,
                    path,
                    **kwargs,
                )
            except httpx.RequestError as exc:
                increment(
                    "ade_github_api_errors_total",
                    labels={"status": "network"},
                )
                raise GitHubAPIError(
                    "GitHub API connection failed."
                ) from exc

            rate_limited = response.status_code == 429 or (
                response.status_code == 403
                and response.headers.get("x-ratelimit-remaining") == "0"
            )
            if rate_limited and attempt < 2:
                retry_after = self._rate_limit_delay(response)
                if retry_after is not None and retry_after <= 5:
                    await asyncio.sleep(retry_after)
                    continue
            observe(
                "ade_github_api_request_duration_seconds",
                time.perf_counter() - started,
                labels={"method": method.upper()},
            )
            increment(
                "ade_github_api_requests_total",
                labels={"method": method.upper()},
            )
            if response.is_error:
                increment(
                    "ade_github_api_errors_total",
                    labels={"status": str(response.status_code)},
                )
                raise GitHubAPIError(
                    f"GitHub API returned HTTP {response.status_code}.",
                    status_code=response.status_code,
                )
            return response
        raise GitHubAPIError("GitHub API retry budget was exhausted.")

    @staticmethod
    def _rate_limit_delay(response: httpx.Response) -> float | None:
        retry_after = response.headers.get("retry-after")
        if retry_after is not None:
            try:
                return max(0.0, float(retry_after))
            except ValueError:
                return None
        reset_at = response.headers.get("x-ratelimit-reset")
        if reset_at is not None:
            try:
                return max(0.0, float(reset_at) - time.time())
            except ValueError:
                return None
        return None

    async def get_pull_request(
        self,
        owner: str,
        repo: str,
        pull_number: int,
    ) -> dict[str, Any]:
        response = await self._request(
            "GET",
            f"/repos/{owner}/{repo}/pulls/{pull_number}",
        )
        return response.json()

    async def get_pull_request_files(
        self,
        owner: str,
        repo: str,
        pull_number: int,
    ) -> list[dict[str, Any]]:
        files: list[dict[str, Any]] = []

        for page in range(1, 31):
            response = await self._request(
                "GET",
                f"/repos/{owner}/{repo}/pulls/{pull_number}/files",
                params={
                    "per_page": 100,
                    "page": page,
                },
            )

            page_files = response.json()

            if not isinstance(page_files, list):
                raise GitHubAPIError(
                    "Unexpected response while fetching PR files."
                )

            files.extend(page_files)

            if len(page_files) < 100:
                break
            if page == 30:
                raise GitHubAPIError(
                    "Pull request file list exceeds the supported pagination limit."
                )

        return files

    async def get_repository(
        self,
        owner: str,
        repo: str,
    ) -> dict[str, Any]:
        response = await self._request("GET", f"/repos/{owner}/{repo}")
        return response.json()

    async def get_pull_request_diff(
        self,
        owner: str,
        repo: str,
        pull_number: int,
    ) -> str:
        response = await self._request(
            "GET",
            f"/repos/{owner}/{repo}/pulls/{pull_number}",
            headers={
                "Accept": "application/vnd.github.diff",
            },
        )
        return response.text


    async def create_pull_request_review(
        self,
        owner: str,
        repo: str,
        pull_number: int,
        commit_id: str,
        body: str,
        comments: list[dict[str, Any]],
        event: str = "COMMENT",
    ) -> dict[str, Any]:
        if event not in {"COMMENT", "APPROVE", "REQUEST_CHANGES"}:
            raise ValueError("Unsupported pull request review event.")

        response = await self._request(
            "POST",
            f"/repos/{owner}/{repo}/pulls/{pull_number}/reviews",
            json={
                "commit_id": commit_id,
                "body": body,
                "event": event,
                "comments": comments,
            },
        )

        return response.json()


    async def create_commit_on_new_branch(
        self,
        owner: str,
        repo: str,
        *,
        branch: str,
        base_commit_sha: str,
        message: str,
        files: dict[str, str],
    ) -> str:
        """Commit file contents on a new branch. Never moves a branch."""
        root = f"/repos/{owner}/{repo}/git"
        base = await self.get_repository_tree(owner, repo, base_commit_sha)
        modes = {
            entry["path"]: entry["mode"]
            for entry in base["tree"]
            if entry.get("type") == "blob"
        }
        if not set(files) <= set(modes):
            raise GitHubAPIError("A file to update is missing from the base.")
        tree = await self._request("POST", f"{root}/trees", json={
            "base_tree": base["root_tree_sha"],
            "tree": [
                {
                    "path": path,
                    "mode": modes[path],
                    "type": "blob",
                    "content": content,
                }
                for path, content in files.items()
            ],
        })
        tree_sha = tree.json()["sha"]
        commit = await self._request("POST", f"{root}/commits", json={
            "message": message,
            "tree": tree_sha,
            "parents": [base_commit_sha],
        })
        commit_sha = commit.json()["sha"]
        try:
            await self._request("POST", f"{root}/refs", json={
                "ref": f"refs/heads/{branch}",
                "sha": commit_sha,
            })
            return commit_sha
        except GitHubAPIError as exc:
            if exc.status_code != 422:
                raise
        # The branch exists, e.g. after an interrupted attempt. Reuse it only
        # if it holds exactly this change.
        current = await self.get_repository_branch(owner, repo, branch)
        existing = await self.get_repository_commit(
            owner,
            repo,
            current["commit_sha"],
        )
        if (
            existing["tree"]["sha"] != tree_sha
            or [parent["sha"] for parent in existing["parents"]]
            != [base_commit_sha]
        ):
            raise GitHubAPIError("The fix branch holds different changes.")
        return current["commit_sha"]

    async def find_pull_request_by_branch(
        self,
        owner: str,
        repo: str,
        branch: str,
    ) -> dict[str, Any] | None:
        response = await self._request(
            "GET",
            f"/repos/{owner}/{repo}/pulls",
            params={"head": f"{owner}:{branch}", "state": "all"},
        )
        pulls = response.json()
        return pulls[0] if pulls else None

    async def create_pull_request(
        self,
        owner: str,
        repo: str,
        *,
        head: str,
        base: str,
        title: str,
        body: str,
    ) -> dict[str, Any]:
        response = await self._request(
            "POST",
            f"/repos/{owner}/{repo}/pulls",
            json={"head": head, "base": base, "title": title, "body": body},
        )
        return response.json()

    async def get_file_content(
        self,
        owner: str,
        repo: str,
        path: str,
        ref: str,
    ) -> str:
        encoded_path = quote(path, safe="/")

        response = await self._request(
            "GET",
            f"/repos/{owner}/{repo}/contents/{encoded_path}",
            params={"ref": ref},
        )

        data = response.json()

        if data.get("type") != "file":
            raise GitHubAPIError(
                f"Expected a file, received: {data.get('type')}"
            )

        encoding = data.get("encoding")
        encoded_content = data.get("content")

        if encoding != "base64":
            raise GitHubAPIError(
                f"Unsupported encoding for {path}: {encoding}"
            )

        if not isinstance(encoded_content, str) or (
            not encoded_content.strip() and data.get("size") != 0
        ):
            raise GitHubAPIError(
                f"GitHub returned empty content for {path}"
            )

        try:
            normalized_content = "".join(encoded_content.split())
            padded_content = (
                normalized_content
                + "=" * (-len(normalized_content) % 4)
            )

            decoded_content = base64.b64decode(
                padded_content,
                validate=True,
            )

            return decoded_content.decode("utf-8")

        except (ValueError, UnicodeDecodeError) as exc:
            raise GitHubAPIError(
                f"Could not decode file content for {path}: {exc}"
            ) from exc

    async def get_file_content_with_sha(
        self,
        owner: str,
        repo: str,
        path: str,
        ref: str,
        *,
        max_bytes: int,
    ) -> tuple[str, str]:
        encoded_path = quote(path, safe="/")
        response = await self._request(
            "GET",
            f"/repos/{owner}/{repo}/contents/{encoded_path}",
            params={"ref": ref},
        )
        data = response.json()
        if not isinstance(data, dict) or data.get("type") != "file":
            raise GitHubAPIError("Expected a repository file.")
        file_sha = data.get("sha")
        if not isinstance(file_sha, str):
            raise GitHubAPIError("GitHub omitted the repository file SHA.")
        declared_size = data.get("size")
        if isinstance(declared_size, int) and declared_size > max_bytes:
            raise GitHubAPIError("Repository file exceeds the size limit.")
        if data.get("encoding") != "base64":
            raise GitHubAPIError("Unsupported repository file encoding.")
        encoded_content = data.get("content")
        if not isinstance(encoded_content, str):
            raise GitHubAPIError("GitHub returned invalid file content.")

        try:
            normalized = "".join(encoded_content.split())
            padded = normalized + "=" * (-len(normalized) % 4)
            content_bytes = base64.b64decode(padded, validate=True)
            if len(content_bytes) > max_bytes:
                raise GitHubAPIError(
                    "Repository file exceeds the size limit."
                )
            content = content_bytes.decode("utf-8")
        except (ValueError, UnicodeDecodeError) as exc:
            raise GitHubAPIError(
                "Could not decode repository file content."
            ) from exc
        return content, file_sha

    async def get_repository_blob(
        self,
        owner: str,
        repo: str,
        blob_sha: str,
        *,
        max_bytes: int,
    ) -> tuple[bytes, str]:
        if not re.fullmatch(r"[0-9a-fA-F]{40}", blob_sha):
            raise ValueError("Invalid Git blob SHA.")
        response = await self._request(
            "GET",
            f"/repos/{owner}/{repo}/git/blobs/{blob_sha}",
        )
        data = response.json()
        if not isinstance(data, dict):
            raise GitHubAPIError("Unexpected Git blob response.")
        actual_sha = data.get("sha")
        declared_size = data.get("size")
        if (
            not isinstance(actual_sha, str)
            or actual_sha.lower() != blob_sha.lower()
        ):
            raise GitHubAPIError("GitHub returned an unexpected blob SHA.")
        if (
            not isinstance(declared_size, int)
            or declared_size < 0
            or declared_size > max_bytes
        ):
            raise GitHubAPIError("Repository blob exceeds the size limit.")
        if data.get("encoding") != "base64":
            raise GitHubAPIError("Unsupported Git blob encoding.")
        encoded_content = data.get("content")
        if not isinstance(encoded_content, str):
            raise GitHubAPIError("GitHub returned invalid Git blob content.")
        try:
            normalized = "".join(encoded_content.split())
            padded = normalized + "=" * (-len(normalized) % 4)
            content = base64.b64decode(padded, validate=True)
        except ValueError as exc:
            raise GitHubAPIError("Could not decode Git blob content.") from exc
        if len(content) != declared_size or len(content) > max_bytes:
            raise GitHubAPIError("GitHub returned an invalid Git blob size.")
        return content, actual_sha.lower()

    async def get_repository_branch(
        self,
        owner: str,
        repo: str,
        branch: str,
    ) -> dict[str, Any]:
        encoded_branch = quote(branch, safe="")
        response = await self._request(
            "GET",
            f"/repos/{owner}/{repo}/branches/{encoded_branch}",
        )
        data = response.json()
        commit = data.get("commit") if isinstance(data, dict) else None
        if (
            not isinstance(data, dict)
            or not isinstance(commit, dict)
            or not isinstance(commit.get("sha"), str)
        ):
            raise GitHubAPIError("Unexpected repository branch response.")
        return {
            "name": data.get("name"),
            "commit_sha": commit["sha"],
            "protected": bool(data.get("protected", False)),
        }

    async def get_repository_tree(
        self,
        owner: str,
        repo: str,
        ref: str,
        commit_data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """
        Fetch the complete Git tree for a commit, branch, or tag.

        First tries GitHub's recursive tree endpoint.
        If GitHub reports a truncated result, traverses each
        subtree individually to avoid silently missing files.
        """

        # Resolve the supplied commit/branch/tag to a Git commit.
        if commit_data is None:
            commit_data = await self.get_repository_commit(
                owner=owner,
                repo=repo,
                ref=ref,
            )

        root_tree_sha = commit_data["tree"]["sha"]
        commit_sha = commit_data["sha"]
        parents = commit_data.get("parents", [])
        parent_sha = (
            parents[0].get("sha")
            if parents and isinstance(parents[0], dict)
            else None
        )

        # First attempt: fetch the complete tree recursively.
        tree_response = await self._request(
            "GET",
            f"/repos/{owner}/{repo}/git/trees/{root_tree_sha}",
            params={"recursive": "1"},
        )

        tree_data = tree_response.json()

        if not tree_data.get("truncated", False):
            return {
                "commit_sha": commit_sha,
                "parent_sha": parent_sha,
                "root_tree_sha": root_tree_sha,
                "tree": tree_data["tree"],
                "truncated": False,
            }

        # Fallback: traverse subtrees individually.
        all_entries: list[dict[str, Any]] = []
        pending_trees: list[tuple[str, str]] = [
            (root_tree_sha, "")
        ]

        while pending_trees:
            current_tree_sha, prefix = pending_trees.pop()

            response = await self._request(
                "GET",
                f"/repos/{owner}/{repo}/git/trees/{current_tree_sha}",
            )

            current_data = response.json()

            for entry in current_data.get("tree", []):
                entry_path = (
                    f"{prefix}/{entry['path']}"
                    if prefix
                    else entry["path"]
                )

                normalized_entry = {
                    **entry,
                    "path": entry_path,
                }

                all_entries.append(normalized_entry)

                if entry["type"] == "tree":
                    pending_trees.append(
                        (entry["sha"], entry_path)
                    )

        return {
            "commit_sha": commit_sha,
            "parent_sha": parent_sha,
            "root_tree_sha": root_tree_sha,
            "tree": all_entries,
            "truncated": False,
        }

    async def get_repository_commit(
        self,
        owner: str,
        repo: str,
        ref: str,
    ) -> dict[str, Any]:
        response = await self._request(
            "GET",
            f"/repos/{owner}/{repo}/git/commits/{ref}",
        )
        return response.json()

    async def compare_commits(
        self,
        owner: str,
        repo: str,
        base: str,
        head: str,
    ) -> list[dict[str, Any]]:
        response = await self._request(
            "GET",
            f"/repos/{owner}/{repo}/compare/{base}...{head}",
            params={"per_page": 100},
        )
        files = response.json().get("files")
        if not isinstance(files, list):
            raise GitHubAPIError("GitHub returned no commit comparison files.")
        return files

    async def get_workflow_run(
        self,
        owner: str,
        repo: str,
        run_id: int,
    ) -> dict[str, Any]:
        response = await self._request(
            "GET",
            f"/repos/{owner}/{repo}/actions/runs/{run_id}",
        )
        data = response.json()
        if not isinstance(data, dict):
            raise GitHubAPIError("Unexpected workflow run response.")
        return data

    async def get_workflow_jobs(
        self,
        owner: str,
        repo: str,
        run_id: int,
        *,
        max_pages: int = 10,
    ) -> list[dict[str, Any]]:
        jobs: list[dict[str, Any]] = []
        for page in range(1, max_pages + 1):
            response = await self._request(
                "GET",
                f"/repos/{owner}/{repo}/actions/runs/{run_id}/jobs",
                params={"per_page": 100, "page": page},
            )
            data = response.json()
            page_jobs = data.get("jobs") if isinstance(data, dict) else None
            if not isinstance(page_jobs, list):
                raise GitHubAPIError("Unexpected workflow jobs response.")
            jobs.extend(
                job for job in page_jobs
                if isinstance(job, dict)
            )
            if len(page_jobs) < 100:
                return jobs
        raise GitHubAPIError(
            f"Workflow run {run_id} exceeds the job pagination limit."
        )

    async def get_workflow_runs_for_commit(
        self,
        owner: str,
        repo: str,
        head_sha: str,
        *,
        max_pages: int = 3,
    ) -> list[dict[str, Any]]:
        runs: list[dict[str, Any]] = []
        for page in range(1, max_pages + 1):
            response = await self._request(
                "GET",
                f"/repos/{owner}/{repo}/actions/runs",
                params={
                    "head_sha": head_sha,
                    "per_page": 100,
                    "page": page,
                },
            )
            data = response.json()
            page_runs = (
                data.get("workflow_runs")
                if isinstance(data, dict)
                else None
            )
            if not isinstance(page_runs, list):
                raise GitHubAPIError("Unexpected workflow runs response.")
            runs.extend(
                run for run in page_runs
                if isinstance(run, dict)
            )
            if len(page_runs) < 100:
                return runs
        raise GitHubAPIError(
            f"Commit {head_sha} exceeds the workflow-run pagination limit."
        )

    async def get_check_suite(
        self,
        owner: str,
        repo: str,
        check_suite_id: int,
    ) -> dict[str, Any]:
        response = await self._request(
            "GET",
            f"/repos/{owner}/{repo}/check-suites/{check_suite_id}",
        )
        data = response.json()
        if not isinstance(data, dict):
            raise GitHubAPIError("Unexpected check suite response.")
        return data

    async def get_check_runs_for_suite(
        self,
        owner: str,
        repo: str,
        check_suite_id: int,
        *,
        max_pages: int = 10,
    ) -> list[dict[str, Any]]:
        runs: list[dict[str, Any]] = []
        for page in range(1, max_pages + 1):
            response = await self._request(
                "GET",
                f"/repos/{owner}/{repo}/check-suites/"
                f"{check_suite_id}/check-runs",
                params={"per_page": 100, "page": page},
            )
            data = response.json()
            page_runs = data.get("check_runs") if isinstance(data, dict) else None
            if not isinstance(page_runs, list):
                raise GitHubAPIError("Unexpected check runs response.")
            runs.extend(
                run for run in page_runs
                if isinstance(run, dict)
            )
            if len(page_runs) < 100:
                return runs
        raise GitHubAPIError(
            f"Check suite {check_suite_id} exceeds the check-run pagination limit."
        )

    async def get_workflow_job_logs(
        self,
        owner: str,
        repo: str,
        job_id: int,
        *,
        max_bytes: int,
    ) -> bytes:
        path = f"/repos/{owner}/{repo}/actions/jobs/{job_id}/logs"
        chunks: list[bytes] = []
        total = 0
        try:
            async with self._client.stream(
                "GET",
                path,
                follow_redirects=True,
                timeout=30.0,
            ) as response:
                if response.is_error:
                    raise GitHubAPIError(
                        "GitHub workflow log request failed with "
                        f"HTTP {response.status_code}."
                    )
                async for chunk in response.aiter_bytes():
                    total += len(chunk)
                    if total > max_bytes:
                        raise GitHubAPIError(
                            "GitHub workflow log archive exceeds the size limit."
                        )
                    chunks.append(chunk)
        except httpx.RequestError as exc:
            raise GitHubAPIError(
                "GitHub workflow log connection failed."
            ) from exc
        return b"".join(chunks)
