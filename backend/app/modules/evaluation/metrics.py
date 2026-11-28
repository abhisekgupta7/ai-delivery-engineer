from collections.abc import Iterable

from pydantic import BaseModel, ConfigDict, Field

FindingKey = tuple[str, str, int]


class FindingMetrics(BaseModel):
    model_config = ConfigDict(extra="forbid")

    true_positives: int = Field(ge=0)
    false_positives: int = Field(ge=0)
    false_negatives: int = Field(ge=0)
    precision: float = Field(ge=0, le=1)
    recall: float = Field(ge=0, le=1)
    f1: float = Field(ge=0, le=1)


def calculate_finding_metrics(
    expected: Iterable[FindingKey],
    predicted: Iterable[FindingKey],
) -> FindingMetrics:
    expected_set = set(expected)
    predicted_set = set(predicted)
    true_positives = len(expected_set & predicted_set)
    false_positives = len(predicted_set - expected_set)
    false_negatives = len(expected_set - predicted_set)
    precision = (
        true_positives / len(predicted_set)
        if predicted_set
        else float(not expected_set)
    )
    recall = (
        true_positives / len(expected_set)
        if expected_set
        else float(not predicted_set)
    )
    f1 = (
        2 * precision * recall / (precision + recall)
        if precision + recall
        else 0.0
    )

    return FindingMetrics(
        true_positives=true_positives,
        false_positives=false_positives,
        false_negatives=false_negatives,
        precision=precision,
        recall=recall,
        f1=f1,
    )
