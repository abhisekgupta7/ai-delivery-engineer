import sqlite3
from collections.abc import Iterable


def totals_by_status(
    orders: Iterable[sqlite3.Row],
    totals: dict[str, int] | None = None,
) -> dict[str, int]:
    """Add up order totals per status, optionally on top of earlier totals."""
    totals = dict(totals or {})
    for order in orders:
        status = order["status"]
        totals[status] = totals.get(status, 0) + order["total_cents"]
    return totals
