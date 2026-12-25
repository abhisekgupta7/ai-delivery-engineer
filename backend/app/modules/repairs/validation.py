import ast
import difflib
import hashlib
import json

from tree_sitter_language_pack import get_parser

from app.modules.ci.redaction import redact_secrets
from app.modules.repairs.schemas import (
    PatchContentDraft,
    PatchFileChange,
    PatchProposal,
    RepairPlan,
    validate_repairable_path,
)
from app.modules.repositories.indexer import get_language


class RepairValidationError(ValueError):
    pass


def is_repairable_path(path: str) -> bool:
    try:
        validate_repairable_path(path)
    except ValueError:
        return False
    return True


def _digest_json(value: dict) -> str:
    payload = json.dumps(
        value,
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def repair_plan_digest(plan: RepairPlan) -> str:
    return _digest_json(plan.model_dump(
        mode="json",
        exclude={"plan_id"},
    ))


def patch_proposal_digest(proposal: PatchProposal) -> str:
    return _digest_json(proposal.model_dump(
        mode="json",
        exclude={"proposal_id", "patch_digest"},
    ))


def make_unified_diff(path: str, original: str, proposed: str) -> str:
    return "".join(difflib.unified_diff(
        original.splitlines(keepends=True),
        proposed.splitlines(keepends=True),
        fromfile=f"a/{path}",
        tofile=f"b/{path}",
        n=3,
        lineterm="\n",
    ))


def _parses(path: str, content: str) -> bool:
    """Whether the source is valid. Unknown file types count as valid."""
    if path.endswith(".json"):
        try:
            json.loads(content)
        except ValueError:
            return False
        return True
    language = get_language(path)
    if language is None:
        return True
    if language == "python":
        try:
            ast.parse(content)
        except (SyntaxError, ValueError):
            return False
        return True
    tree = get_parser(language).parse(content.encode("utf-8"))
    return not tree.root_node.has_error


def create_patch_proposal(
    *,
    plan: RepairPlan,
    draft: PatchContentDraft,
    base_files: dict[str, tuple[str, str]],
    max_file_bytes: int,
    max_files: int,
) -> PatchProposal:
    planned_paths = {change.file_path for change in plan.changes}
    generated_paths = [item.file_path for item in draft.files]
    if len(generated_paths) != len(set(generated_paths)):
        raise RepairValidationError("Patch contains duplicate file paths.")
    if len(generated_paths) > max_files:
        raise RepairValidationError("Patch exceeds the file-count limit.")
    if not set(generated_paths) <= planned_paths:
        raise RepairValidationError(
            "Patch contains files outside the validated plan."
        )

    changes: list[PatchFileChange] = []
    for generated in draft.files:
        path = generated.file_path
        if not is_repairable_path(path):
            raise RepairValidationError(
                "Patch includes a restricted repository path."
            )
        base = base_files.get(path)
        if base is None:
            raise RepairValidationError(
                "Patch references a file absent from the source snapshot."
            )
        original, base_file_sha = base
        if "\x00" in original or redact_secrets(original) != original:
            raise RepairValidationError(
                "Patch generation is blocked for files containing secrets."
            )
        if (
            "\x00" in generated.content
            or redact_secrets(generated.content) != generated.content
        ):
            raise RepairValidationError(
                "Generated patch contains secret-like content."
            )
        if len(generated.content.encode("utf-8")) > max_file_bytes:
            raise RepairValidationError("Patch file exceeds the size limit.")
        if generated.content == original:
            continue
        # A file that did not parse before, such as JSON with comments, tells
        # us nothing about the patch.
        if _parses(path, original) and not _parses(path, generated.content):
            raise RepairValidationError("Patch breaks the syntax of a file.")

        diff = make_unified_diff(path, original, generated.content)
        if not diff:
            continue
        if redact_secrets(diff) != diff:
            raise RepairValidationError(
                "Generated diff contains secret-like content."
            )
        changes.append(PatchFileChange(
            file_path=path,
            base_file_sha=base_file_sha,
            proposed_content=generated.content,
            unified_diff=diff,
        ))

    if not changes:
        raise RepairValidationError("Patch generation produced no changes.")

    plan_digest = repair_plan_digest(plan)
    proposal_fields = {
        "repository": plan.repository,
        "target_ref": plan.target_ref,
        "base_commit_sha": plan.base_commit_sha,
        "plan_digest": plan_digest,
        "summary": redact_secrets(draft.summary)[:3000],
        "files": [change.model_dump(mode="json") for change in changes],
    }
    proposal_digest = _digest_json(proposal_fields)
    return PatchProposal(
        **proposal_fields,
        patch_digest=proposal_digest,
    )


def verify_patch_proposal(proposal: PatchProposal) -> None:
    if patch_proposal_digest(proposal) != proposal.patch_digest:
        raise RepairValidationError("Patch proposal digest mismatch.")
    if not proposal.files:
        raise RepairValidationError("Patch proposal contains no file changes.")
    paths = [item.file_path for item in proposal.files]
    if len(paths) != len(set(paths)):
        raise RepairValidationError("Patch proposal repeats a file path.")
    if any(not is_repairable_path(path) for path in paths):
        raise RepairValidationError(
            "Patch proposal includes a restricted path."
        )
    if any(
        redact_secrets(item.proposed_content) != item.proposed_content
        or redact_secrets(item.unified_diff) != item.unified_diff
        for item in proposal.files
    ):
        raise RepairValidationError(
            "Patch proposal contains secret-like content."
        )
