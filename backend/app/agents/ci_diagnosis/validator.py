from collections import Counter

from app.core.config import settings
from app.modules.ci.redaction import redact_secrets
from app.modules.ci.schemas import (
    CIDiagnosisDraft,
    CIDiagnosisFinding,
    CIDiagnosisValidationStats,
    CIContext,
)


def validate_diagnosis(
    draft: CIDiagnosisDraft,
    context: CIContext,
) -> tuple[CIDiagnosisDraft, CIDiagnosisValidationStats]:
    jobs = {failure.job_id: failure for failure in context.failures}
    accepted: list[CIDiagnosisFinding] = []
    rejected: Counter[str] = Counter()
    seen: set[tuple[str, str, str]] = set()

    for finding in draft.findings:
        if finding.confidence < settings.ci_min_confidence:
            rejected["below_confidence_threshold"] += 1
            continue
        job = jobs.get(finding.job_id)
        if job is None:
            rejected["job_not_failed_in_context"] += 1
            continue

        supported_classes = {signal.category for signal in job.signals}
        if finding.failure_class not in supported_classes:
            rejected["unsupported_failure_class"] += 1
            continue

        if finding.step_name and finding.step_name not in {
            step.name for step in job.failed_steps
        }:
            rejected["step_not_failed_in_context"] += 1
            continue

        evidence_lines = {
            line.strip()
            for line in job.log_excerpt.splitlines()
            if line.strip()
        }
        evidence_lines.update(
            signal.evidence.strip()
            for signal in job.signals
            if signal.evidence.strip()
        )
        evidence_lines.update(
            (
                f"Step '{step.name}' concluded "
                f"{step.conclusion or 'failure'}."
            )
            for step in job.failed_steps
        )
        evidence = finding.evidence.strip()
        if not evidence or not any(
            evidence in source_line
            for source_line in evidence_lines
        ):
            rejected["evidence_not_in_failed_job"] += 1
            continue

        key = (
            finding.job_id,
            finding.failure_class.value,
            evidence.casefold(),
        )
        if key in seen:
            rejected["duplicate"] += 1
            continue
        seen.add(key)
        accepted.append(CIDiagnosisFinding.model_validate({
            **finding.model_dump(),
            "title": redact_secrets(finding.title)[:180],
            "root_cause": redact_secrets(finding.root_cause)[:3000],
            "evidence": redact_secrets(evidence)[:1000],
            "recommendations": [
                redact_secrets(item)[:2000]
                for item in finding.recommendations
            ],
        }))

    if len(accepted) > settings.ci_max_findings:
        rejected["max_findings_exceeded"] += (
            len(accepted) - settings.ci_max_findings
        )
        accepted = accepted[:settings.ci_max_findings]
    return (
        CIDiagnosisDraft(
            summary=redact_secrets(draft.summary)[:3000],
            findings=accepted,
        ),
        CIDiagnosisValidationStats(
            generated=len(draft.findings),
            accepted=len(accepted),
            rejected=len(draft.findings) - len(accepted),
            rejected_reasons=dict(rejected),
        ),
    )
