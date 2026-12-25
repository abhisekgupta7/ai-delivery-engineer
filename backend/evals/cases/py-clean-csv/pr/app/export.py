import csv
import io
import sqlite3
from collections.abc import Iterable

COLUMNS = ("id", "product_id", "quantity", "total_cents", "status")


def orders_to_csv(orders: Iterable[sqlite3.Row]) -> str:
    """Return orders as CSV text with a header row."""
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(COLUMNS)
    for order in orders:
        writer.writerow([order[column] for column in COLUMNS])
    return output.getvalue()
