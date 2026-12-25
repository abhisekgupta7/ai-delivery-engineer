import sqlite3


def set_note(db: sqlite3.Connection, order_id: int, note: str) -> None:
    """Save the staff note for an order, replacing any earlier one."""
    with db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS order_notes "
            "(order_id INTEGER PRIMARY KEY, note TEXT NOT NULL)"
        )
        db.execute(
            "INSERT INTO order_notes (order_id, note) VALUES (?, ?) "
            "ON CONFLICT (order_id) DO UPDATE SET note = excluded.note",
            (order_id, note),
        )
