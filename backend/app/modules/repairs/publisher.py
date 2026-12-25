import logging

from app.integrations.github.client import GitHubClient
from app.modules.repairs.schemas import (
    FIX_BRANCH_PREFIX,
    PatchProposal,
    PublishedFix,
    RepairApprovalKind,
)
from app.modules.repairs.service import load_verified_base_files
from app.modules.repairs.store import SqlAlchemyRepairStore, get_repair_store
from app.modules.repairs.validation import (
    RepairValidationError,
    verify_patch_proposal,
)

logger = logging.getLogger(__name__)


def _fix_body(proposal: PatchProposal) -> str:
    # Model text must not be able to notify GitHub users or teams.
    summary = proposal.summary.replace("@", "@\u200b")
    paths = "\n".join(f"- `{item.file_path}`" for item in proposal.files)
    return (
        "## AI-generated fix\n\n"
        f"{summary}\n\n"
        f"**Files changed**\n{paths}\n\n"
        f"Based on commit {proposal.base_commit_sha}.\n\n"
        "_A person approved opening this pull request, but the fix has not "
        "been verified. Check the CI result and review the diff before "
        "merging._"
    )


async def publish_approved_fix(
    github: GitHubClient,
    proposal: PatchProposal,
    approval_id: str,
    *,
    organization_id: str,
    store: SqlAlchemyRepairStore | None = None,
) -> PublishedFix:
    """Open a pull request holding an approved patch.

    The change goes to a new branch targeting the reviewed branch. Existing
    branches are never modified and nothing is merged.
    """
    verify_patch_proposal(proposal)
    active_store = store or get_repair_store()
    active_store.require_approval(
        approval_id,
        proposal,
        RepairApprovalKind.PUBLISH_GITHUB_PR,
        organization_id=organization_id,
    )
    if proposal.target_ref.startswith(FIX_BRANCH_PREFIX):
        raise RepairValidationError("Fix branches cannot be repaired again.")

    owner, repo = proposal.repository.split("/", 1)
    branch = f"{FIX_BRANCH_PREFIX}{proposal.patch_digest[:12]}"
    pull = await github.find_pull_request_by_branch(owner, repo, branch)
    created = pull is None
    if pull is None:
        await load_verified_base_files(github, proposal)
        await github.create_commit_on_new_branch(
            owner,
            repo,
            branch=branch,
            base_commit_sha=proposal.base_commit_sha,
            message=(
                f"fix: AI-proposed repair for {proposal.base_commit_sha[:7]}"
            ),
            files={
                item.file_path: item.proposed_content
                for item in proposal.files
            },
        )
        pull = await github.create_pull_request(
            owner,
            repo,
            head=branch,
            base=proposal.target_ref,
            title=f"AI fix for {proposal.target_ref}"[:250],
            body=_fix_body(proposal),
        )
        active_store.record_audit(
            proposal,
            "github_pr_published",
            organization_id=organization_id,
            details={"branch": branch, "pull_number": pull["number"]},
        )
        logger.info(
            "Approved repair published",
            extra={
                "repository": proposal.repository,
                "proposal_digest": proposal.patch_digest,
                "pull_number": pull["number"],
            },
        )
    return PublishedFix(
        proposal_digest=proposal.patch_digest,
        branch=branch,
        target_ref=proposal.target_ref,
        pull_number=pull["number"],
        url=pull["html_url"],
        created=created,
    )
