import threading
from collections import defaultdict


_lock = threading.Lock()
_counters: dict[tuple[str, tuple[tuple[str, str], ...]], int] = defaultdict(int)
_gauges: dict[tuple[str, tuple[tuple[str, str], ...]], float] = {}
_observations: dict[
    tuple[str, tuple[tuple[str, str], ...]],
    tuple[int, float],
] = defaultdict(lambda: (0, 0.0))


def _key(name: str, labels: dict[str, str] | None):
    normalized = tuple(sorted((labels or {}).items()))
    return name, normalized


def increment(
    name: str,
    amount: int = 1,
    *,
    labels: dict[str, str] | None = None,
) -> None:
    if amount < 0:
        raise ValueError("Counter increments cannot be negative.")
    with _lock:
        _counters[_key(name, labels)] += amount


def set_gauge(
    name: str,
    value: float,
    *,
    labels: dict[str, str] | None = None,
) -> None:
    with _lock:
        _gauges[_key(name, labels)] = value


def observe(
    name: str,
    value: float,
    *,
    labels: dict[str, str] | None = None,
) -> None:
    if value < 0:
        raise ValueError("Metric observations cannot be negative.")
    key = _key(name, labels)
    with _lock:
        count, total = _observations[key]
        _observations[key] = count + 1, total + value


def render_prometheus() -> str:
    with _lock:
        counters = list(_counters.items())
        gauges = list(_gauges.items())
        observations = list(_observations.items())

    lines: list[str] = []
    for (name, labels), value in counters:
        lines.append(f"{name}{_render_labels(labels)} {value}")
    for (name, labels), value in gauges:
        lines.append(f"{name}{_render_labels(labels)} {value}")
    for (name, labels), (count, total) in observations:
        rendered = _render_labels(labels)
        lines.append(f"{name}_count{rendered} {count}")
        lines.append(f"{name}_sum{rendered} {total:.6f}")
    return "\n".join(lines) + "\n"


def _render_labels(labels: tuple[tuple[str, str], ...]) -> str:
    if not labels:
        return ""
    rendered = []
    for key, value in labels:
        escaped = (
            value.replace("\\", "\\\\")
            .replace('"', '\\"')
            .replace("\n", "\\n")
        )
        rendered.append(f'{key}="{escaped}"')
    values = ",".join(rendered)
    return "{" + values + "}"
